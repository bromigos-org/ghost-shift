"""What "Unit tests (as a copy)" runs on a pull request (2026-12-23): the whole copy, or a short one.

    python3 tests/copy_select.py --short true|false --out FILE      (in a checkout; ci.yml's copy job)
    python3 tests/copy_select.py --short true --base REF --out FILE (the lab forge's lab-pull.yml: HEAD is the pull request's own commit)

A ghost's pull request (`--short true`: its author is an app) runs a short copy: the test modules that can see the
change, the guards that read the whole repository, and every module in tests/copy_only_failures.txt (each once failed
only in the copy). FILE then holds their names, one a line, for tests/run_suite.py (SUITE_ONLY). The merge line runs
the whole copy on every group before anything lands, so what the short copy leaves out is still tested before main.

The whole copy, and an empty FILE, when: `--short false` (a builder's pull request, the merge line, main); the change
cannot be read (HEAD is no merge of the pull request onto its base: its first parent is the base; or, with --base,
REF is not there, has no commit in common with HEAD, or HEAD changes nothing since); or the change
touches what decides or runs the copy (WHOLE_ON).

Either way one line says what runs: "short copy: N of M modules, because ..." or "whole copy, because ...".

Why (2026-12-23): 36 pull request runs of agents waited for the shared runners at 19:35 PT, most of them ghosts'
finished changes, the oldest for three hours. Over 41 failures that only the copy found in a week, this selection
would have caught 36 (88%); the short copy took 0.40 of the whole one's time at the median.

A module is chosen when the change touches it, when it imports or names (NAME.py) a changed module or helper, when it
names another changed file, or when it reads the whole repository (os.walk, rglob, git ls-files, .glob()).
"""
import argparse
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
LIST = HERE / "copy_only_failures.txt"
# What decides or runs the copy: a change to any of them runs the whole copy.
WHOLE_ON = {"tests/run_suite.py", "tests/run_suite.sh", "tests/make_copy.py", "tests/copy_select.py", ".github/workflows/ci.yml", ".forgejo/workflows/lab-pull.yml"}
IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+\(?([^\n)]*)|import\s+([^\n#]+))", re.M)
FULL = re.compile(r"from\s+[\w.]+\s+import\s+\(([^)]*)\)")
WHOLE_REPO = re.compile(r"os\.walk|rglob|ls-files|\.glob\(")


def names(text: str) -> set:
    out = set()
    for a, b, c in IMPORT.findall(text):
        out.update(re.findall(r"\w+", f"{a.replace('.', ' ')} {b} {c}"))
    for block in FULL.findall(text):
        out.update(re.findall(r"\w+", block))
    out.update(re.findall(r"\b(\w+)\.py\b", text))
    return out


def ever_failed(path: pathlib.Path = LIST) -> set:
    return {line.strip().removesuffix(".py") for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")}


def changed_files(root: pathlib.Path, base: str = "") -> list | None:
    """The files the pull request changes: HEAD (GitHub's merge of it) against its first parent (the base), or HEAD (its
    own commit) against where it left `base`. None: HEAD is no merge, its parent is not here, or that place can't be seen."""
    git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)  # noqa: E731
    if base:
        left = git("merge-base", base, "HEAD").stdout.strip()
        diff = git("diff", "--name-only", "--no-renames", left, "HEAD") if left else None
        return None if not diff or diff.returncode else diff.stdout.splitlines() or None
    parents = git("rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    if len(parents) != 3:
        return None
    diff = git("diff", "--name-only", parents[1], "HEAD")
    if diff.returncode:
        return None
    return [line for line in diff.stdout.splitlines() if line]


def guard_modules(root: pathlib.Path) -> list:
    """The guards over all files: test modules that read the whole repository (WHOLE_REPO). tests/guards_check.py runs
    them for a ghost's change before the gate."""
    return sorted(t.stem for t in (root / "tests").glob("test_*.py") if WHOLE_REPO.search(t.read_text(encoding="utf-8", errors="replace")))


def choose(root: pathlib.Path, changed: list) -> tuple:
    """(the module names to run, why), from the changed files."""
    paths = [pathlib.PurePath(p) for p in changed]
    mods = {p.stem for p in paths if p.suffix == ".py" and not p.name.startswith("test_") and p.stem != "__init__"}
    other = {p.name for p in paths if p.suffix != ".py"}
    touched = {p.stem for p in paths if len(p.parts) == 2 and p.parts[0] == "tests" and p.name.startswith("test_")}
    helpers = {p.stem for p in paths if p.parts and p.parts[0] == "tests" and p.suffix == ".py" and not p.name.startswith("test_")}
    near, guards = set(), set()
    for t in sorted((root / "tests").glob("test_*.py")):
        text = t.read_text(encoding="utf-8", errors="replace")
        if WHOLE_REPO.search(text):
            guards.add(t.stem)
        elif t.stem in touched or names(text) & (mods | helpers) or any(o in text for o in other):
            near.add(t.stem)
    listed = ever_failed(root / "tests" / LIST.name) if (root / "tests" / LIST.name).exists() else set()
    every = {t.stem for t in (root / "tests").glob("test_*.py")}
    run = (near | guards | listed) & every
    why = f"{len(changed)} changed file(s): {len(near)} near the change, {len(guards)} guard(s) over all files, {len(listed & every)} that once failed only in the copy"
    return sorted(run), why, len(every)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--short", required=True, choices=("true", "false"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--base", default="")
    a = ap.parse_args(argv)
    root = HERE.parent
    out = pathlib.Path(a.out)
    out.write_text("")
    if a.short != "true":
        print("whole copy, because this is no ghost's pull request (a builder's, the merge line's group, or main)")
        return 0
    changed = changed_files(root, a.base)
    if changed is None:
        print("whole copy, because the change can't be read (HEAD is no merge of the pull request onto its base, or where it left the base can't be seen)")
        return 0
    decides = sorted(set(changed) & WHOLE_ON)
    if decides:
        print(f"whole copy, because the change touches what decides or runs the copy: {', '.join(decides)}")
        return 0
    run, why, every = choose(root, changed)
    out.write_text("".join(f"{name}\n" for name in run))
    print(f"short copy: {len(run)} of {every} modules, because {why}; the merge line runs the whole copy before it lands")
    return 0


if __name__ == "__main__":
    sys.exit(main())
