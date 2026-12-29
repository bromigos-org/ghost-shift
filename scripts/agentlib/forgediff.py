"""The text of a change between two trees, as `git diff` writes it, for a
repository on the lab forge (agentlib/forgeread.py `compare_diff`): Forgejo's
own diff of a comparison is no part of its API. Made by git from the files
alone, in a folder of its own that holds nothing else: no clone, no hook, no
configuration, no attributes of the change's own. Every file is held to the
name its content has in git before anything is said of it.

Standard library and git.
"""

from __future__ import annotations

import os
import subprocess
import tempfile

__all__ = ["between", "Unmade"]

SECONDS = 120


class Unmade(Exception):
    """No diff, and why."""


def between(before: dict, after: dict, content, max_bytes: int) -> tuple[str, bool]:
    """(the diff, was it cut at `max_bytes`). `before`, `after`: path -> (type, mode, sha), the entries that differ.
    `content(path, sha)`: that file's bytes."""
    with tempfile.TemporaryDirectory(prefix="forge-diff-") as folder:
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": folder, "GIT_DIR": os.path.join(folder, "git"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

        def said(*words, given: bytes = b"", **more) -> bytes:
            try:
                return subprocess.run(["git", *words], input=given, capture_output=True, timeout=SECONDS, check=True, cwd=folder, env={**env, **more}).stdout
            except (OSError, subprocess.SubprocessError) as error:
                raise Unmade(f"git {words[0]}: {type(error).__name__}") from error

        def git(*words, given: bytes = b"", **more) -> str:
            return said(*words, given=given, **more).decode("ascii", "replace").strip()

        def listed(index: dict) -> bytes:
            return said("ls-files", "-z", **index)
        git("init", "--quiet", "--bare", "--template=", "--object-format=sha1", env["GIT_DIR"])
        held: set = set()
        trees = []
        for n, side in enumerate((before, after)):
            lines = []
            for path, (kind, mode, sha) in sorted(side.items()):
                if "\0" in path:
                    raise Unmade("a file's name out of shape")
                if kind == "blob" and sha not in held:
                    if git("hash-object", "-w", "-t", "blob", "--stdin", given=content(path, sha)) != sha:
                        raise Unmade(f"{path}: not the content its name in git says")
                    held.add(sha)
                lines.append(f"{mode} {sha}\t{path}\0")
            index = {"GIT_INDEX_FILE": os.path.join(folder, f"index{n}")}
            git("update-index", "-z", "--index-info", given="".join(lines).encode("utf-8", "surrogateescape"), **index)
            if {name for name in listed(index).split(b"\0") if name} != {path.encode("utf-8", "surrogateescape") for path in side}:
                raise Unmade("a file's name git doesn't take, which it leaves out without a word")
            trees.append(git("write-tree", "--missing-ok", **index))
        out = os.path.join(folder, "diff")
        with open(out, "wb") as handle:
            try:
                subprocess.run(["git", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "--src-prefix=a/", "--dst-prefix=b/", *trees, "--"],
                               stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.DEVNULL, timeout=SECONDS, check=True, cwd=folder, env=env)
            except (OSError, subprocess.SubprocessError) as error:
                raise Unmade(f"git diff: {type(error).__name__}") from error
        with open(out, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    return raw[:max_bytes].decode("utf-8", "replace"), len(raw) > max_bytes
