#!/usr/bin/env python3
"""A pull request must not quietly undo work merged on main just before it (ci.yml,
the `test` job; docs/kept-work.md).

#2525 (2026-12-10) was a branch whose files came from a tree older than four merges.
Its one commit sat on top of main, so its diff deleted those four pull requests' work
(#2463, #2472, #2475 and most of #2489), and every check stayed green: their tests went
with them. A branch overwritten by a stale copy, or a merge of main resolved the wrong
way, looks exactly like that.

This reads what the pull request's own diff removes (its merge base with main to its
head), blames those lines at the merge base, and names each pull request merged on main
in the last WINDOW_HOURS whose added lines it removes in bulk: at least MIN_LINES of them
and at least SHARE of what that pull request added. A pull request whose point is to
remove one says so in its description, one line each: `Undoes: #2475` or
`Undoes: #2475 (why)`. Then it passes, and the log lists what it undoes and why.
A ghost or a builder writes that line only when the removal is the point of the change,
never to get past this check (docs/coordination.md, "Removing merged work").

    python3 scripts/kept_work.py --base BASE --head HEAD [--body-file F]
    python3 scripts/kept_work.py --github     # in CI: the pull request's merge commit

Exit 0 when nothing is lost or all of it is declared, 1 when something is (the message names each pull request
and the files), 2 on bad arguments. Standard library and git only; a few seconds.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field

WINDOW_HOURS = 72
MIN_LINES = 5
SHARE = 0.5
MOST_COMMITS = 400

PR_SUBJECT = re.compile(r"\(#(\d+)\)\s*$")
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+)")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def git(*args: str, cwd: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@dataclass
class Merged:
    sha: str
    number: str | None
    subject: str
    added: int = 0
    lost: int = 0
    files: dict[str, int] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"#{self.number}" if self.number else self.sha[:10]


def recent(base: str, cwd: str | None = None) -> dict[str, Merged]:
    """Commits that reached the base's first-parent line in the window before the base,
    each under the pull request that brought it. A merge commit's branch commits count
    as that merge's (a squash merge is its own one commit)."""
    at = int(git("log", "-1", "--format=%ct", base, cwd=cwd).strip())
    since = at - WINDOW_HOURS * 3600
    out = git("log", "--first-parent", f"--max-count={MOST_COMMITS}", "--format=%H %ct %P%x09%s", base, cwd=cwd)
    found: dict[str, Merged] = {}
    # A shallow clone's oldest commit takes the blame for every line older than it: the
    # window ends before it, never counting it as a pull request's work.
    shallow = set(_shallow(cwd))
    for line in out.splitlines():
        head, _, subject = line.partition("\t")
        sha, when, *parents = head.split()
        if int(when) < since or sha in shallow:
            break
        match = PR_SUBJECT.search(subject) or MERGE_SUBJECT.match(subject)
        merged = Merged(sha, match.group(1) if match else None, PR_SUBJECT.sub("", subject).strip())
        found[sha] = merged
        if len(parents) > 1:
            for inner in git("rev-list", f"{parents[0]}..{sha}", cwd=cwd).split():
                found.setdefault(inner, merged)
    return found


def _shallow(cwd: str | None = None) -> list[str]:
    path = git("rev-parse", "--git-path", "shallow", cwd=cwd).strip()
    path = os.path.join(cwd or "", path) if not os.path.isabs(path) else path
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().split()
    except FileNotFoundError:
        return []


def removed(base: str, head: str, cwd: str | None = None) -> dict[str, set[int]]:
    """Per file at the base, the line numbers the diff from the base to the head removes.
    Renames are followed, so a moved file is not a removed one."""
    out = git("diff", "-M", "--no-color", "--no-ext-diff", "-U0", base, head, cwd=cwd)
    lines: dict[str, set[int]] = defaultdict(set)
    path = None
    for line in out.splitlines():
        if line.startswith("--- "):
            path = None if line == "--- /dev/null" else line[6:] if line.startswith("--- a/") else None
        elif path and (m := HUNK.match(line)):
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            lines[path].update(range(start, start + count))
    return {p: n for p, n in lines.items() if n}


def blame(base: str, path: str, cwd: str | None = None) -> dict[int, str]:
    """Each line of the file at the base, by the commit that last wrote it."""
    out = git("blame", "--porcelain", base, "--", path, cwd=cwd)
    owner: dict[int, str] = {}
    for line in out.splitlines():
        parts = line.split(" ")
        if len(parts) in (3, 4) and len(parts[0]) == 40 and parts[1].isdigit() and parts[2].isdigit():
            owner[int(parts[2])] = parts[0]
    return owner


def added(sha: str, cwd: str | None = None) -> int:
    total = 0
    for line in git("diff", "--numstat", "-M", f"{sha}^1", sha, cwd=cwd).splitlines():
        plus = line.split("\t", 1)[0]
        total += int(plus) if plus.isdigit() else 0
    return total


UNDOES = re.compile(r"(?im)^[ \t>*_-]*Undoes:[ \t]*(.+)$")
UNDONE = re.compile(r"(?:#(\d+)|\b([0-9a-f]{7,40})\b)")


def undoes(body: str) -> dict[str, str]:
    """The pull request's `Undoes: #N` and `Undoes: #N (why)` lines: each named pull
    request (or merge commit, by at least 7 hex digits) with its why, empty if none."""
    named: dict[str, str] = {}
    for line in UNDOES.findall(body or ""):
        why = re.search(r"\((.+)\)\s*$", line)
        names = line[:why.start()] if why else line
        for number, sha in UNDONE.findall(names):
            named[f"#{number}" if number else sha] = why.group(1).strip() if why else ""
    return named


def declared(merged: Merged, named: dict[str, str]) -> str | None:
    """The why given for undoing this one, or None when the body does not name it."""
    if merged.number and f"#{merged.number}" in named:
        return named[f"#{merged.number}"]
    for key, why in named.items():
        if not key.startswith("#") and merged.sha.startswith(key):
            return why
    return None


def lost_work(base: str, head: str, cwd: str | None = None) -> list[Merged]:
    """The pull requests merged in the window whose work the diff from the base to the
    head removes in bulk, most lines first."""
    window = recent(base, cwd)
    if not window:
        return []
    found: dict[str, Merged] = {}
    for path, numbers in removed(base, head, cwd).items():
        for number, sha in blame(base, path, cwd).items():
            if number in numbers and sha in window:
                merged = window[sha]
                found.setdefault(merged.sha, merged)
                merged.lost += 1
                merged.files[path] = merged.files.get(path, 0) + 1
    lost = []
    for merged in found.values():
        if merged.lost < MIN_LINES:
            continue
        merged.added = added(merged.sha, cwd)
        if merged.added and merged.lost >= SHARE * merged.added:
            lost.append(merged)
    return sorted(lost, key=lambda m: -m.lost)


def _line(merged: Merged, why: str | None = None) -> str:
    where = ", ".join(sorted(merged.files, key=lambda p: -merged.files[p])[:6])
    more = len(merged.files) - 6
    because = f" Why: {why}." if why else ""
    return (f"- {merged.name} ({merged.subject}): {merged.lost} of the {merged.added} lines it added are removed, "
            f"in {where}{f' and {more} more' if more > 0 else ''}.{because}")


def message(lost: list[Merged], undone: list[tuple[Merged, str]] = ()) -> str:
    lines = ["This pull request would undo work merged on main before it, and its description does not say so:"]
    lines += [_line(merged) for merged in lost]
    if undone:
        lines.append("Its description says it undoes these on purpose:")
        lines += [_line(merged, why) for merged, why in undone]
    lines += ["A branch made from an older copy of these files does this: rebase it onto main and keep their lines.",
              "Only when removing that work is the point of the change, add one line per pull request to the description, "
              "`Undoes: #1234 (why)`. Never add it to get past this check (docs/coordination.md, \"Removing merged work\")."]
    return "\n".join(lines)


def passed(undone: list[tuple[Merged, str]]) -> str:
    if not undone:
        return f"Keeps the work merged on main in the {WINDOW_HOURS} hours before its base."
    lines = ["Undoes work merged on main before it, as its description says (`Undoes:`):"]
    lines += [_line(merged, why) for merged, why in undone]
    return "\n".join(lines)


def github(cwd: str | None = None) -> tuple[str, str, str] | None:
    """In a pull request's CI run: its merge base with main, its head, and its
    description. None outside a pull request (a push to main, the merge queue), where
    there is nothing to compare."""
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return None
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as handle:
        pull = json.load(handle)["pull_request"]
    parents = git("log", "-1", "--format=%P", "HEAD", cwd=cwd).split()
    if len(parents) != 2:
        return None
    main, head = parents
    try:
        base = git("merge-base", main, head, cwd=cwd).strip()
    except subprocess.CalledProcessError:
        # The branch forked before the history the job checked out (500 commits).
        print("::warning::The pull request's merge base with main is older than the history checked out: not compared.")
        return None
    return base, head, pull.get("body") or ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--body-file", help="the pull request's description, for its `Undoes:` lines")
    parser.add_argument("--github", action="store_true", help="read the pull request from GitHub Actions' event")
    args = parser.parse_args(argv)
    if args.github:
        found = github()
        if found is None:
            print("Not a pull request's merge commit, or no merge base in reach: nothing to compare.")
            return 0
        base, head, body = found
    elif args.base and args.head:
        base = git("merge-base", args.base, args.head).strip()
        head = args.head
        body = ""
        if args.body_file:
            with open(args.body_file, encoding="utf-8") as handle:
                body = handle.read()
    else:
        parser.error("--base and --head, or --github")
        return 2
    named = undoes(body)
    lost, undone = [], []
    for merged in lost_work(base, head):
        why = declared(merged, named)
        if why is None:
            lost.append(merged)
        else:
            undone.append((merged, why))
    if lost:
        print(message(lost, undone))
        return 1
    print(passed(undone))
    return 0


if __name__ == "__main__":
    sys.exit(main())
