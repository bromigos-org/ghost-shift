"""The engine in a business's control repository: which files are the engine's, taking a
newer engine into a copy, and which engine a copy carries (docs/new-business.md, "Taking a
newer engine").

    python3 scripts/engine.py take --into DIR --commit SHA [--check] [--checks quick|none] [--json]
    python3 scripts/engine.py version [--repo DIR] [--json]
    python3 scripts/engine.py files [--json]

`take` copies this engine (the directory this script is in) into the control repository
checked out at DIR: every engine directory mirrored, so a file the engine removed goes too,
and nothing of the business's own touched (`business.yml`, `policy.yml`, `schedules/`,
`projects.yml`, its tests of its own values, its decisions, ...: BUSINESS below). It writes
`.engine.json` there, which says the engine's commit, puts the workflows in the form the
business's `accounts.source` asks for (scripts/account_source.py --write), and with
`--checks quick` (the default) runs in DIR what proves the copy loads with that business's own files:
`scripts/plan.py --check` and `scripts/account_source.py` (do the workflows match its
`accounts.source`?). The whole suite and the copy suite run in the pull request's CI, as on
every change. `--check` changes nothing and says what would change.

It is not run from a checkout a person happens to have: the desktop's `business engine take`
fetches the engine at one commit into an empty directory and runs this from there, so a
detached head or another branch can't be what lands. Run by hand, it refuses a source that
is a git checkout whose HEAD is not `--commit` or that has changes.

Exit status: 0 taken (or nothing to take), 1 a check failed in DIR (the files are copied:
read the output), 2 bad arguments or DIR isn't a control repository, 3 the source isn't the
commit it says.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = ".engine.json"

# The engine: mirrored whole, but for BUSINESS inside them.
# harness: the engine has none since ghost moved to its own repository (ghost.lock.json names it;
# work.yml checks it out at ghost.lock.json's commit for each run). Still listed, so a take
# removes the old copy from a business's repository like any file the engine removed.
ENGINE_DIRS = (".github", "broker", "desk", "deskview", "docs", "harness", "lead", "prompts", "scripts", "sessions", "shell", "templates", "tests")
# ghost.lock.json: the repository and commit of ghost whose OpenCode layer work.yml checks out.
ENGINE_FILES = ("THIRD_PARTY_NOTICES.md", ".gitignore", "ghosts/cast.json", "ghosts/legacy-callsigns.json", "ghost.lock.json")
# A business's own, inside the engine's directories: never copied, never removed.
BUSINESS = ("docs/decisions/", "tests/test_this_business.py")
# A business's own, at the top (named so `files` can say it; nothing here touches them).
BUSINESS_TOP = ("business.yml", "policy.yml", "schedules/", "pages/", "projects.yml", "security.yml", "goals.md", "tracker.md", "desk.yml", "ghosts.yml",
                "README.md", "data/", "tracker-snapshot.txt", ".engine-business", "review-rules.yml",
                "ghost-companies.json", "standing-decisions.yml", "company-rules.yml")
KEEP_README = "docs/decisions/README.md"      # the engine's: how a business writes its decisions
# A business's own files inside the engine's directories (its own workflows
# and scripts, like the sandbox's proofs): listed one path per line in this
# file at its top. The take never copies, changes or removes them. A path
# the engine has is never one of them, so this cannot keep an engine file
# from being updated (`business_files` drops those, and `take` says so).
BUSINESS_FILES = ".engine-business"
MAX_BUSINESS_FILES = 50
_BUSINESS_PATH = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,6}")
SKIP = {"__pycache__", ".pytest_cache", "node_modules", ".venv"}
# The engine repository's own builds (images and packages of the engine): a
# copy carries them as engine files, but every job is guarded by
# vars.ENGINE_BUILDS, set on the engine's repository alone, so they never run
# in a copy (tests/test_workflows.py holds every job to it).
ENGINE_BUILDS = ("broker.yml", "merge-queue.yml", "controller.yml", "lead.yml", "shell.yml", "sessions.yml", "diagrams.yml", "deskview.yml", "desk-image.yml")
_SHA = re.compile(r"[0-9a-f]{40}")


def business_own(path: str, extra: frozenset = frozenset()) -> bool:
    if path == KEEP_README:
        return False
    return path in extra or any(path == b or (b.endswith("/") and path.startswith(b)) for b in BUSINESS)


def business_files(dst: str, engine: set) -> tuple[frozenset, list]:
    """(the business's own files its `.engine-business` lists, the lines it
    refused and why). A line is a relative path inside one of the engine's
    directories, with no `..` and at most MAX_BUSINESS_FILES of them; a
    path the engine itself has is refused (the engine's files are always
    taken)."""
    path = os.path.join(dst, BUSINESS_FILES)
    if not os.path.isfile(path):
        return frozenset(), []
    keep, refused = set(), []
    with open(path, encoding="utf-8") as handle:
        lines = [line.strip() for line in handle if line.strip() and not line.lstrip().startswith("#")]
    for line in lines[:MAX_BUSINESS_FILES]:
        top = line.split("/", 1)[0]
        if not _BUSINESS_PATH.fullmatch(line) or ".." in line.split("/") or top not in ENGINE_DIRS:
            refused.append(f"{line}: not a plain path inside the engine's directories")
        elif line in engine:
            refused.append(f"{line}: the engine has this file, so it is always taken")
        else:
            keep.add(line)
    refused += [f"{line}: more than {MAX_BUSINESS_FILES} lines" for line in lines[MAX_BUSINESS_FILES:]]
    return frozenset(keep), refused


def source_own(src: str) -> frozenset:
    """The files a source that is itself a business's copy lists in its own
    `.engine-business` (each a plain path inside the engine's directories):
    that business's, never the engine's, so never taken from it. The engine
    lists none (tests/test_engine_take.py holds it), so a take from the
    engine at a commit is unchanged; a take from a copy (a copy's own suite
    takes from where it runs, tests/test_engine_take_templates.py) carries
    the engine alone, as a take from the engine would."""
    listed, _refused = business_files(src, set())
    return listed


def engine_files(root: str, extra: frozenset = frozenset()) -> list[str]:
    """Every file of the engine under `root`, as paths from it, sorted;
    without `extra` (a business's own files, `business_files`)."""
    out = []
    for top in ENGINE_DIRS:
        base = os.path.join(root, top)
        for here, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP)
            for name in files:
                if name.endswith(".pyc"):
                    continue
                rel = os.path.relpath(os.path.join(here, name), root).replace(os.sep, "/")
                if not business_own(rel, extra):
                    out.append(rel)
    out += [f for f in ENGINE_FILES if os.path.isfile(os.path.join(root, f))]
    return sorted(out)


def _same(a: str, b: str) -> bool:
    """Byte for byte. Not filecmp.cmp: it caches by size and modification time,
    and a file just copied with its time kept can look unchanged when it isn't."""
    with open(a, "rb") as one, open(b, "rb") as other:
        return one.read() == other.read()


def plan(src: str, dst: str) -> dict:
    """{"add", "change", "remove", "same"}: what taking `src` into `dst` would do."""
    want = set(engine_files(src, source_own(src)))
    keep, _refused = business_files(dst, want)
    have = set(engine_files(dst, keep))
    add = sorted(want - have)
    change = sorted(f for f in want & have if not _same(os.path.join(src, f), os.path.join(dst, f)))
    remove = sorted(have - want)
    return {"add": add, "change": change, "remove": remove, "same": len(want & have) - len(change)}


def apply(src: str, dst: str, todo: dict) -> None:
    for rel in todo["add"] + todo["change"]:
        target = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(src, rel), target)
    for rel in todo["remove"]:
        os.remove(os.path.join(dst, rel))
        parent = os.path.dirname(os.path.join(dst, rel))
        while parent != dst and os.path.isdir(parent) and not os.listdir(parent):
            os.rmdir(parent)
            parent = os.path.dirname(parent)


def _git(cwd: str, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def source_is(src: str, commit: str) -> str | None:
    """None when `src` may be taken as `commit`; else why not. A plain directory (a fetched
    tarball) is what it is said to be; a git checkout must be exactly that commit, clean."""
    if _git(src, "rev-parse", "--is-inside-work-tree") != "true":
        return None
    head = _git(src, "rev-parse", "HEAD")
    if head != commit:
        return f"the engine here is at {head or 'an unknown commit'}, not {commit}: fetch that commit, or check it out"
    if _git(src, "status", "--porcelain", "--untracked-files=no"):
        return "the engine here has changes that are not committed: they would be taken as if they were that commit"
    return None


def marker(commit: str, now: datetime, engine: str = "") -> dict:
    return {"schema": 1, "commit": commit, "engine": engine, "taken_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def read_marker(repo: str) -> dict | None:
    try:
        with open(os.path.join(repo, MARKER), encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and _SHA.fullmatch(str(doc.get("commit") or "")) else None


def _env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN", "PYTHONPATH")}


def to_its_form(dst: str, run=subprocess.run) -> dict:
    """The engine's workflows come in one `accounts.source` form; the business's business.yml
    may ask for the other. scripts/account_source.py --write rewrites them (a no-op when they
    already match), in `dst`, with the engine's code just taken."""
    try:
        done = run([sys.executable, "scripts/account_source.py", "--write"], cwd=dst, capture_output=True, text=True, timeout=120, env=_env())
        return {"check": "workflows in this business's accounts.source form", "ok": done.returncode == 0,
                "said": (done.stdout + done.stderr).strip()[-1500:]}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"check": "workflows in this business's accounts.source form", "ok": False, "said": type(error).__name__}


def quick_checks(dst: str, run=subprocess.run) -> list[dict]:
    """What proves the copy loads with the business's own files, run in `dst`."""
    out = []
    env = _env()
    for name, argv in (("plan --check", [sys.executable, "scripts/plan.py", "--check"]),
                       ("workflows match accounts.source", [sys.executable, "scripts/account_source.py"])):
        try:
            done = run(argv, cwd=dst, capture_output=True, text=True, timeout=300, env=env)
            ok, said = done.returncode == 0, (done.stdout + done.stderr).strip()[-1500:]
        except (OSError, subprocess.TimeoutExpired) as error:
            ok, said = False, f"{type(error).__name__}"
        out.append({"check": name, "ok": ok, "said": said})
    return out


def take(src: str, dst: str, commit: str, check: bool = False, checks: str = "quick", now: datetime | None = None,
         engine: str = "", run=subprocess.run) -> tuple[int, dict]:
    now = now or datetime.now(timezone.utc)
    if not _SHA.fullmatch(commit or ""):
        return 2, {"error": "--commit is the engine's full commit (40 hex characters)"}
    if not os.path.isfile(os.path.join(dst, "business.yml")):
        return 2, {"error": f"{dst} has no business.yml: it is not a business's control repository"}
    if os.path.realpath(src) == os.path.realpath(dst):
        return 2, {"error": "the engine and the control repository are the same directory"}
    why = source_is(src, commit)
    if why:
        return 3, {"error": why}
    todo = plan(src, dst)
    own, refused = business_files(dst, set(engine_files(src, source_own(src))))
    before = read_marker(dst)
    report = {"schema": 1, "commit": commit, "was": (before or {}).get("commit"), "add": todo["add"], "change": todo["change"],
              "remove": todo["remove"], "unchanged": todo["same"], "kept": [b for b in BUSINESS + BUSINESS_TOP] + sorted(own), "checks": [],
              "refused": refused,
              "check": check}
    if check:
        return 0, report
    apply(src, dst, todo)
    with open(os.path.join(dst, MARKER), "w", encoding="utf-8") as handle:
        json.dump(marker(commit, now, engine), handle, indent=1)
        handle.write("\n")
    report["checks"] = [to_its_form(dst, run)]
    if checks == "quick":
        report["checks"] += quick_checks(dst, run)
    return (0 if all(c["ok"] for c in report["checks"]) else 1), report


def render(report: dict) -> str:
    if "error" in report:
        return "engine: " + report["error"]
    n = len(report["add"]) + len(report["change"]) + len(report["remove"])
    verb = "would take" if report["check"] else "took"
    lines = [f"Engine {report['commit'][:12]}" + (f" (was {report['was'][:12]})" if report.get("was") else " (no engine recorded before)")
             + f": {verb} {n} file{'s' if n != 1 else ''}: {len(report['add'])} new, {len(report['change'])} changed, "
             f"{len(report['remove'])} removed; {report['unchanged']} already the same."]
    for word, key in (("new", "add"), ("changed", "change"), ("removed", "remove")):
        for rel in report[key][:40]:
            lines.append(f"  {word:<8} {rel}")
        if len(report[key]) > 40:
            lines.append(f"  … and {len(report[key]) - 40} more {word}")
    lines.append("Left as the business has them: " + ", ".join(report["kept"]) + ".")
    lines.append("These workflows are the engine's own and do not run in a copy (vars.ENGINE_BUILDS is set on the engine's repository alone): "
                 + ", ".join(ENGINE_BUILDS) + ".")
    # Said loudly: a file the take removes is one this engine does not have.
    # It is the engine's own old file, or the business's own file that its
    # `.engine-business` does not list; the take cannot tell which.
    for rel in report["remove"]:
        lines.append(f"::warning::{'would remove' if report['check'] else 'removed'} {rel}: the engine does not have it. If it is this business's "
                     f"own, list it in {BUSINESS_FILES} and take again (from git history if it is already gone).")
    for line in report.get("refused") or []:
        lines.append(f"::warning::{BUSINESS_FILES}: {line}")
    for c in report["checks"]:
        lines.append(f"  {'ok  ' if c['ok'] else 'FAIL'} {c['check']}" + ("" if c["ok"] else ": " + c["said"].splitlines()[-1] if c["said"] else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="engine.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    t = sub.add_parser("take")
    t.add_argument("--into", required=True)
    t.add_argument("--commit", required=True)
    t.add_argument("--engine", default="", help="where the engine came from (OWNER/NAME), for the marker")
    t.add_argument("--check", action="store_true")
    t.add_argument("--checks", choices=("quick", "none"), default="quick")
    t.add_argument("--json", action="store_true")
    v = sub.add_parser("version")
    v.add_argument("--repo", default=ROOT)
    v.add_argument("--json", action="store_true")
    f = sub.add_parser("files")
    f.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.verb == "take":
        code, report = take(ROOT, os.path.abspath(args.into), args.commit, args.check, args.checks, engine=args.engine)
        print(json.dumps(report, indent=1) if args.json else render(report))
        return code
    if args.verb == "version":
        doc = read_marker(args.repo)
        if args.json:
            print(json.dumps(doc or {"commit": None}))
        else:
            print(f"engine {doc['commit']} (taken {doc.get('taken_at')})" if doc else "no engine recorded (.engine.json): never taken by engine.py")
        return 0 if doc else 1
    files = engine_files(ROOT, source_own(ROOT))
    print(json.dumps({"engine": files, "business": list(BUSINESS + BUSINESS_TOP)}, indent=1) if args.json else "\n".join(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
