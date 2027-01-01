"""Classify line-level search findings for one checkout without a stop policy."""

from __future__ import annotations

import os
from pathlib import Path
import re

Finding = tuple[str, int, str]
_WITH_PATH = re.compile(r"(.+?):([1-9][0-9]{0,19}):(.*)")
_SINGLE_FILE = re.compile(r"([1-9][0-9]{0,19}):(.*)")


class SearchFindings:
    """Remember (checkout-relative path, line number, text) for one replay.

    Paths are normalized lexically so replay needs no original checkout.
    Callers supply the actual working directory for each search.
    """

    def __init__(self, root: Path):
        self._root = Path(os.path.abspath(root))
        self._seen: set[Finding] = set()

    def claude_grep(self, cwd: Path, inputs: dict, result: dict) -> set[Finding]:
        """Read a Claude Code Grep call and its corresponding tool_result."""
        if (inputs.get("output_mode") != "content" or inputs.get("-n") is False
                or any(inputs.get(flag) for flag in ("-A", "-B", "-C", "context", "multiline"))
                or result.get("type") != "tool_result" or result.get("is_error")):
            return set()
        body = result.get("content")
        target = inputs.get("path")
        single_file = target if isinstance(target, str) and target else ""
        return self._record(cwd, body, single_file) if isinstance(body, str) else set()

    def shell_grep(self, cwd: Path, stdout: str, exit_code: int) -> set[Finding]:
        """Read successful, color-free grep/rg output with filenames and line numbers.

        Callers select simple line-oriented searches without context or headings.
        """
        return self._record(cwd, stdout) if exit_code == 0 else set()

    def _record(self, cwd: Path, body: str, single_file: str = "") -> set[Finding]:
        matches = set()
        for row in body.split("\n"):
            direct = _SINGLE_FILE.fullmatch(row) if single_file else None
            if direct:
                path = single_file
                line, content = direct.groups()
            else:
                located = _WITH_PATH.fullmatch(row)
                if not located:
                    continue
                path, line, content = located.groups()
            absolute = Path(os.path.abspath(cwd / path))
            if absolute != self._root and absolute.is_relative_to(self._root):
                matches.add((absolute.relative_to(self._root).as_posix(), int(line), content))
        new = matches - self._seen
        self._seen.update(new)
        return new
