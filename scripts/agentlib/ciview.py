"""What CI on the default branch runs, shown to the reviewer as context.

A reviewer judging a new test often asks whether CI will run it, and cannot
see `.github/workflows/` on the default branch: the diff shows only what the
change changes, and agents may never change a workflow. Nor can the author
prove it. So the verify job reads the default branch's workflow files from
its own bare repository (this module is given their text), and the reviewer
gets, per workflow and job, the commands the job runs, and for each test file
the change adds or changes, whether one of those commands names it, a glob
in one matches it, or a directory in one holds it.

A line scanner for the shape workflows have (`jobs:`, two-space job keys,
`run:` lines and `run: |` blocks); nothing is evaluated, nothing is run.
Standard library only.
"""

from __future__ import annotations

import fnmatch
import re

__all__ = ["WORKFLOW_DIR", "run_lines", "coverage", "block", "relevant", "MAX_BLOCK_CHARS"]

WORKFLOW_DIR = ".github/workflows/"
MAX_BLOCK_CHARS = 6000
MAX_LINES_PER_JOB = 12
MAX_LINE_CHARS = 300
_JOB = re.compile(r"^  ([A-Za-z0-9_][A-Za-z0-9_.-]*):\s*(?:#.*)?$")
_RUN = re.compile(r"^(\s*)(?:-\s+)?run:\s*(.*)$")
_CI_WORDS = re.compile(r"(?i)(?<![A-Za-z])(ci|workflows?|github actions|pipeline)(?![A-Za-z])")


def run_lines(text: str) -> list[tuple[str, str]]:
    """(job, command line) for every command a workflow's jobs run, in order."""
    out: list[tuple[str, str]] = []
    in_jobs, job, block_indent = False, None, None
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if block_indent is not None:
            if not line.strip() or len(line) - len(line.lstrip()) >= block_indent:
                if line.strip() and job:
                    out.append((job, line.strip()))
                continue
            block_indent = None
        if re.match(r"^jobs:\s*(?:#.*)?$", line):
            in_jobs = True
            continue
        if re.match(r"^[A-Za-z]", line):
            in_jobs = False
            continue
        if not in_jobs:
            continue
        found = _JOB.match(line)
        if found:
            job = found.group(1)
            continue
        found = _RUN.match(line)
        if found and job:
            value = found.group(2).strip()
            if value in ("|", ">", "|-", ">-", "|+", ">+"):
                block_indent = len(found.group(1)) + 2
            elif value:
                if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                out.append((job, value))
    return out


def _covers(command: str, path: str) -> str:
    """How a command reaches a file: `named`, `glob`, `directory` or ''."""
    if path in command:
        return "named"
    for token in re.split(r"[\s'\"=,]+", command):
        raw = token.strip()
        token = raw.rstrip("/")
        if not token or token.startswith("-") or token in (".", "..") or ("/" not in raw and "*" not in raw):
            continue
        token = token[2:] if token.startswith("./") else token
        if any(ch in token for ch in "*?[") and fnmatch.fnmatch(path, token):
            return "glob"
        if path.startswith(token + "/"):
            return "directory"
    return ""


def coverage(workflows: dict[str, str], tests: list[str]) -> list[str]:
    """For each test file, one line: which job's command names it, matches
    it with a glob, or holds it in a directory; or that none does."""
    commands = [(path.rsplit("/", 1)[-1], job, command) for path, text in sorted(workflows.items()) for job, command in run_lines(text)]
    out = []
    for test in sorted(set(tests)):
        found = {}
        for workflow, job, command in commands:
            how = _covers(command, test)
            if how and (how == "named" or (workflow, job) not in found):
                found[(workflow, job)] = how
        if found:
            words = {"named": "names it", "glob": "matches it with a glob", "directory": "runs a directory that holds it"}
            out.append(f"{test}: " + "; ".join(f"{workflow} / {job} {words[how]}" for (workflow, job), how in sorted(found.items())))
        else:
            out.append(f"{test}: no command of these names it, matches it or runs its directory (CI may still run it through a test runner's own "
                       "configuration or default directory)")
    return out


def block(workflows: dict[str, str], tests: list[str]) -> str:
    """The text of the reviewer's block CI ON THE DEFAULT BRANCH, capped."""
    parts = []
    for path, text in sorted(workflows.items()):
        lines = run_lines(text)
        if not lines:
            continue
        parts.append(f"{path}:")
        jobs: dict[str, list[str]] = {}
        for job, command in lines:
            jobs.setdefault(job, []).append(command)
        for job, commands in jobs.items():
            shown = [command[:MAX_LINE_CHARS] for command in commands[:MAX_LINES_PER_JOB]]
            more = len(commands) - len(shown)
            parts.append(f"  job {job}: " + " | ".join(shown) + (f" | (and {more} more)" if more > 0 else ""))
    if tests:
        parts += ["", "Test files this change adds or changes, and what of the above reaches them:"] + [f"- {line}" for line in coverage(workflows, tests)]
    text = "\n".join(parts) or "(no workflow file of the default branch runs a command)"
    return text if len(text) <= MAX_BLOCK_CHARS else text[:MAX_BLOCK_CHARS].rsplit("\n", 1)[0] + "\n(cut to fit)"


def relevant(tests: list[str], *texts: str) -> bool:
    """Is it worth showing: the change adds or changes a test file, or the
    contract, the issue or the pull request text speaks of CI."""
    return bool(tests) or any(_CI_WORDS.search(text or "") for text in texts)
