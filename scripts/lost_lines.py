#!/usr/bin/env python3
"""Which lines of the branch below did this one lose in a merge?

    python3 scripts/lost_lines.py                    # HEAD against origin/main
    python3 scripts/lost_lines.py BASE [HEAD]        # of a stack: the branch it is built on

Run it after every merge or rebase, before a head is sent. A conflict settled
by taking one side of a file drops what the other side had, and nothing says
so: the diff shows it among the change's own lines, and only a test of the
lost lines goes red, if somebody runs that one (control#5128, 2026-12-22: a
merge took back control#4952 that way).

It lists, file by file, each line BASE has and HEAD lacks, or has fewer times,
that no ordinary commit of BASE..HEAD removes. What it lists is not always
wrong: a line both sides changed, joined by hand, is there too. Look at each,
and say in the pull request what it is. Ends with 1 when it lists any, 2 when
it couldn't look. BASE must be in HEAD: merge first. Reads git alone.
"""
from __future__ import annotations

import collections
import subprocess
import sys

_DIFF = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "-U0")


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        raise ValueError(done.stderr.decode("utf-8", "replace").strip() or f"git {arguments[0]} failed")
    return done.stdout.decode("utf-8", "replace")


def removed(diff: str) -> dict:
    """{file: {line, without the space around it: how many times more it is taken out than put in}}."""
    out: dict = collections.defaultdict(collections.Counter)
    path, inside = "", False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, inside = "", False
        elif line.startswith("@@"):
            inside = True
        elif not inside and line.startswith(("--- a/", "+++ b/")):
            path = path or line[6:].rstrip("\t")
        elif inside and line[:1] in ("-", "+") and line[1:].strip():
            out[path][line[1:].strip()] += 1 if line[0] == "-" else -1
    return out


def lost(base: str, head: str) -> dict:
    """{file: [line]}."""
    base, head = (git("rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}").strip() for name in (base, head))
    if git("merge-base", base, head).strip() != base:
        raise ValueError("the base is not all in this head: merge it first")
    meant: dict = collections.defaultdict(collections.Counter)
    for commit in git("rev-list", "--no-merges", f"{base}..{head}").split():
        for path, lines in removed(git("show", "--format=", *_DIFF, commit)).items():
            for line, times in lines.items():
                meant[path][line] += max(times, 0)
    found = {}
    for path, lines in sorted(removed(git("diff", *_DIFF, base, head)).items()):
        gone = [line for line, times in lines.items() if times > meant[path][line]]
        if gone:
            found[path] = gone
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) > 2 or any(word.startswith("-") for word in arguments):
        print(__doc__)
        return 2
    base, head = [*arguments, *("origin/main", "HEAD")[len(arguments):]]
    try:
        found = lost(base, head)
    except (OSError, ValueError) as error:
        print(f"could not look: {error}")
        return 2
    for path, lines in found.items():
        print(f"{path}: {len(lines)}")
        for line in lines:
            print(f"  - {line[:240]}")
    count = sum(map(len, found.values()))
    print(f"{count} line(s) of {base} are gone from {head}, and none of its own commits takes them out." if count else f"Nothing of {base} is lost in {head}.")
    return 1 if count else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
