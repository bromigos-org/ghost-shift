"""Path globs, the way people write them for repositories.

    **      any number of path segments, also none (`**/k8s/**`, `infra/**`)
    *       anything inside one segment (`*.tf`, `jest.config.*`)
    ?       one character inside a segment

`match` is a match of the whole path. `match_any_segment` is for the short
patterns people write when they mean "anywhere": a pattern with no slash is
tried against every segment of the path (each directory name and the file
name), so `*auth*` finds `src/auth/login.py` and `lib/oauth_client.py`.
"""

from __future__ import annotations

import functools
import re

__all__ = ["match", "match_any_segment", "valid", "concrete"]

_VALID = re.compile(r"^[^\x00-\x1f\x7f\\]{1,200}$")


def valid(pattern: str) -> bool:
    """A repository-relative glob: no leading slash, no `..`, no backslash,
    no control characters."""
    if not isinstance(pattern, str) or not _VALID.match(pattern):
        return False
    parts = pattern.split("/")
    return not pattern.startswith("/") and ".." not in parts and "" not in parts


def concrete(pattern: str) -> bool:
    """Does the glob name something? At least one of its path segments must
    be literal (no `*` or `?`): `tests/**`, `**/conftest.py` and
    `src/*.snap` do, `**`, `*`, `*.py` and `**/*` do not."""
    return valid(pattern) and any(part and "*" not in part and "?" not in part for part in pattern.split("/"))


@functools.lru_cache(maxsize=512)
def _compile(pattern: str, ignore_case: bool) -> re.Pattern:
    parts = pattern.split("/")
    out = []
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "**":
            out.append(".*" if last else "(?:[^/]+/)*")
            continue
        piece = "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part)
        out.append(piece if last else piece + "/")
    return re.compile("".join(out), re.S | (re.I if ignore_case else 0))


def match(pattern: str, path: str, ignore_case: bool = False) -> bool:
    return bool(_compile(pattern, ignore_case).fullmatch(path))


def match_any_segment(pattern: str, path: str, ignore_case: bool = False) -> bool:
    if "/" in pattern:
        return match(pattern, path, ignore_case)
    return any(match(pattern, segment, ignore_case) for segment in path.split("/"))
