"""What each commit of a change brought in, commit by commit (docs/security.md).

A pushed branch shows every commit it holds, also what a later one took out
again, so what may not be published is looked for in each of them and not
only in what they come to. Read from the files themselves and not from
patches: a patch leaves out a merge of three branches, says nothing of a file
with a NUL byte, and writes some file names in code.
"""

from __future__ import annotations

import os
import subprocess

__all__ = ["added", "beside", "Unreadable"]

BESIDE = 3                                     # lines on each side that are read with a new one

_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8"}


class Unreadable(Exception):
    """A commit or a file of it could not be read: nothing was checked."""


def _git(bare: str, *args: str) -> bytes:
    try:
        done = subprocess.run(["git", "--git-dir", bare, *args], capture_output=True, timeout=300, env=_ENV)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unreadable(args[0]) from error
    if done.returncode != 0:
        raise Unreadable(args[0])
    return done.stdout


def _changed(bare: str, parent: str, commit: str) -> dict[str, tuple[str, str]]:
    """{path: (blob before, blob after)} of the files a commit wrote, against one parent."""
    parts = _git(bare, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", parent, commit).split(b"\0")
    out = {}
    for about, path in zip(parts[0::2], parts[1::2]):
        _old_mode, mode, before, after, _status = about.decode("ascii").lstrip(":").split()
        if mode != "000000":                                      # not a deletion; a submodule is there for its name alone
            out[path.decode("utf-8", "surrogateescape")] = (before, after) if mode != "160000" else ("0", "0")
    return out


class _Blobs:
    """One `git cat-file --batch`, asked for one object at a time."""

    def __init__(self, bare: str):
        self.run = subprocess.Popen(["git", "--git-dir", bare, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_ENV)

    def lines(self, blob: str) -> tuple[list[str], bool]:
        """(the file's lines, whether it holds a NUL byte). A file with NULs is
        read twice: with a line end for each, so that words stay apart, and
        without them, so that words written two bytes a letter are read too."""
        if set(blob) == {"0"}:
            return [], False
        try:
            self.run.stdin.write(blob.encode("ascii") + b"\n")
            self.run.stdin.flush()
            head = self.run.stdout.readline().split()
            if len(head) != 3 or head[1] != b"blob":
                raise Unreadable("blob")
            data = self.run.stdout.read(int(head[2]))
            if len(data) != int(head[2]) or self.run.stdout.read(1) != b"\n":
                raise Unreadable("blob")
        except OSError as error:
            raise Unreadable("blob") from error
        texts = [data] if b"\0" not in data else [data.replace(b"\0", b"\n"), data.replace(b"\0", b"")]
        return [line for text in texts for line in text.decode("utf-8", "replace").split("\n")], len(texts) > 1

    def close(self) -> None:
        self.run.kill()
        self.run.wait()
        self.run.stdin.close() if not self.run.stdin.closed else None
        self.run.stdout.close()


def beside(lines: list):
    """[(text, text of its old lines alone)] for each stretch of new lines with
    the BESIDE lines around it: a string put together over two commits stands
    there whole, and the second commit's new lines alone don't show it."""
    out, block, last = [], [], -1
    wanted = sorted({near for at, (_, _, new) in enumerate(lines) if new for near in range(max(0, at - BESIDE), min(len(lines), at + BESIDE + 1))})
    for at in [*wanted, None]:
        if block and (at is None or at != last + 1):
            out.append(("\n".join(line for _, line, _new in block), "\n".join(line for _, line, new in block if not new)))
            block = []
        if at is not None:
            block.append(lines[at])
            last = at
    return out


def added(bare: str, head: str, own: list[str]):
    """(commit, its first parent, path, [(line number, line, new)], binary) for
    each file each of the change's own commits wrote, oldest commit first.
    `new`: the line was in none of the commit's parents' version of that file.
    A merge's own part is what none of its parents had. `own`: the
    `--not ...` that leaves the commits before the change out. Every file has
    its row, for its name. Raises Unreadable."""
    blobs = _Blobs(bare)
    try:
        for row in _git(bare, "rev-list", "--reverse", "--topo-order", "--parents", head, *own).decode("ascii").splitlines():
            commit, *parents = row.split()
            if not parents:
                raise Unreadable("a commit with no parent")
            changed = [_changed(bare, parent, commit) for parent in parents]
            for path in sorted(set(changed[0]).intersection(*changed[1:])):
                before = {line for one in changed for line in blobs.lines(one[path][0])[0]}
                lines, binary = blobs.lines(changed[0][path][1])
                yield commit, parents[0], path, [(number, line, line not in before) for number, line in enumerate(lines, 1)], binary
    finally:
        blobs.close()
