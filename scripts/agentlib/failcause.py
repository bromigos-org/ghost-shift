"""Why a run failed: the infrastructure, or the change.

On 2026-12-03, 257 of 537 work runs and 86 of 100 reviews failed, and the
fleet started most of them again on a paid plan. Read from their logs, most
were not the writer's doing:

  * GitHub's allowance ran out (`403 API rate limit exceeded for
    installation`) in the jobs after the model: "Check the commits",
    "Record the verdict";
  * the account broker refused a ticket, or held the account at its limit,
    before any model ran;
  * the tests job could not find the repository's toolchain
    (`flutter: command not found`, exit 127), and the red tests went back
    to the writer as findings it could never fix;
  * an artifact upload's connection was reset, the egress proxy's name did
    not resolve, or a run went to a runner its repository may not use.

`classify` reads a failure's own words (a step's error line, the end of a
test command's output, its exit code) and names one cause from CAUSES, or
"" when nothing infrastructural is in it: then the change is presumed to
be at fault, as before. Every cause here is infrastructure: a run that
failed on one is never re-run on a paid plan for it (docs/how-it-works.md,
"When a run fails on infrastructure").

Standard library only. The text it reads is untrusted; it only matches it.
"""

from __future__ import annotations

import re

__all__ = ["CAUSES", "classify", "words", "checked", "tool_missing"]

# Each cause and what it means, in the run report's words.
CAUSES = {
    "github_allowance": "GitHub's API allowance ran out",
    "account_held": "the Claude account was held at its limit by the account broker",
    "broker_refused": "the account broker refused the job's ticket",
    "home_unknown": "the account broker does not know where the repository lives, GitHub or our own forge",
    "broker_down": "the account broker or the model gateway could not be reached",
    "sign_in": "a sign-in was refused (an expired or revoked token)",
    "tool_missing": "a tool the tests need is not installed on the runner",
    "runner_lost": "the runner was lost or shut down under the job",
    "disk_full": "the runner ran out of disk space",
    "network": "the runner's network failed (a reset connection, a name that did not resolve)",
    "mirror_down": "the lab's copy of the private repositories could not be read, so a public change could not be compared with it",
    "lane_mismatch": "the run was sent to a runner its repository may not use",
    # Never read from a failure's words: the run's own preparation says it (scripts/work.py `prepare`). It breaks no path:
    # the next copy ends it, and the one ticket it stopped waits for that (planner.py `copy_wait`).
    "ledgers_stale": "the lab's copy of the ledgers was too old to read, or not there in time",
    # Nor this: a person's label that came after the plan (agentlib/latehold.py). It breaks no path, and the plan heeds the label.
    "late_hold": "a hold was put on the ticket after its start was planned",
    # Nor these three: what stopped a run in its own preparation, where that says it. They break no path; a ticket that one
    # of them stopped twice in a row waits before a third start (planner.py `prepare_wait`). Any other stop there has no
    # name, and so no wait: two of those may have two causes.
    "history_missing": "git could not bring the history the earlier work builds on",
    "scope_unreadable": "the scope that holds for the ticket could not be read",
    "wrong_machine": "it was started for machines its repository does not build on",
    # Nor this: the job that records the verdict says it (scripts/work.py `told_if_unkept`). It breaks no path: the ticket goes on.
    "verdict_unkept": "the lab did not keep the review's verdict",
    # Never read from a failure's words: the Reviews line says it (agentlib/spentplans.py).
    "plans_spent": "every model that may review the change is on a spent plan",
}

_PATTERNS = (
    ("github_allowance", re.compile(r"API rate limit exceeded|secondary rate limit|GitHub's allowance ran out", re.I)),
    ("account_held", re.compile(r"account \d{1,2} is at its limit until|hands out no token for it", re.I)),
    ("home_unknown", re.compile(r"account broker does not know where \S+ lives", re.I)),
    ("broker_refused", re.compile(r"account broker refused", re.I)),
    ("broker_down", re.compile(r"could not reach the account broker|(?:broker|gateway)\b[^\n]{0,60}\b(?:unreachable|unavailable|502|503|504)|"
                               r"\b(?:502 Bad Gateway|503 Service Unavailable|504 Gateway Time-?out)\b", re.I)),
    ("sign_in", re.compile(r"\b401\b[^\n]{0,40}(?:unauthori[sz]ed|authentication)|authentication_error|OAuth token (?:has )?expired|"
                           r"invalid (?:bearer|x-api-key|api key)", re.I)),
    ("runner_lost", re.compile(r"runner has received a shutdown signal|lost communication with the server|"
                               r"The self-hosted runner: [^\n]{0,80} lost", re.I)),
    ("disk_full", re.compile(r"No space left on device|ENOSPC", re.I)),
    ("lane_mismatch", re.compile(r"so its agent runs belong on `[^`\n]{1,80}`", re.I)),
    ("network", re.compile(r"\b(?:ECONNRESET|EAI_AGAIN|ETIMEDOUT|ECONNREFUSED)\b|getaddrinfo|Unable to make request|"
                           r"Temporary failure in name resolution|Connection reset by peer", re.I)),
)

# `<tool>: command not found` (bash), `<tool>: not found` (sh): a program
# named by its bare name, not a path the change could have removed.
_NOT_FOUND = re.compile(r"(?:^|[\s:])([A-Za-z][A-Za-z0-9_.+-]{0,40}): (?:command )?not found\b", re.M)


# Programs the runner's image or the tests job provides, never a file of the
# change: missing, they are the runner's whatever the exit code. A script
# under `set -e` or a Python wrapper turns the shell's 127 into 1 (yield
# audit, 2026-12-14: `helm: command not found` exit 1 seven times on one
# ticket, `rustc: command not found` exit 1 four times on another, Python's
# `No such file or directory: 'helm'`, Rust's `linker `cc` not found`), and
# each went back to the writer as findings.
KNOWN_TOOLS = frozenset((
    "cargo", "rustc", "rustup", "rustfmt", "flutter", "dart", "go", "gofmt", "node", "npm", "npx", "pnpm", "yarn",
    "corepack", "helm", "kubectl", "kubeconform", "kustomize", "uv", "poetry", "gradle", "mvn", "java", "swift",
    "terraform", "tofu", "cc", "gcc", "clang", "ld", "pkg-config", "cmake", "ninja", "shellcheck", "ansible-playbook",
    "ansible-lint", "yamllint", "docker", "podman", "qemu-img", "ffmpeg",
))
# Python's exec of a program it cannot find: `FileNotFoundError: [Errno 2]
# No such file or directory: 'helm'`; Rust's `linker `cc` not found`.
_NO_PROGRAM = re.compile(r"No such file or directory: '([A-Za-z][A-Za-z0-9_.+-]{0,40})'")
_NO_LINKER = re.compile(r"linker `([A-Za-z][A-Za-z0-9_.+-]{0,40})` not found")


def tool_missing(text: str, exit_code=None) -> str:
    """The bare name of a program the runner lacks, or "": any name the
    shell could not find with exit 127; with any other failing exit code,
    only a program of KNOWN_TOOLS (a bare name a change cannot remove)."""
    text = str(text or "")
    if exit_code == 127:
        found = _NOT_FOUND.search(text)
        if found:
            return found.group(1)
    if exit_code in (None, 0):
        return ""
    for pattern in (_NOT_FOUND, _NO_PROGRAM, _NO_LINKER):
        for found in pattern.finditer(text):
            if found.group(1) in KNOWN_TOOLS:
                return found.group(1)
    return ""


def classify(text: str, exit_code=None) -> str:
    """The infrastructure cause in a failure's words (CAUSES), or ""."""
    text = str(text or "")[-20000:]
    for cause, pattern in _PATTERNS:
        if pattern.search(text):
            return cause
    if tool_missing(text, exit_code):
        return "tool_missing"
    return ""


def words(cause: str) -> str:
    return CAUSES.get(cause, "")


def checked(value) -> str:
    """A cause from an untrusted report: one of CAUSES, else ""."""
    return value if isinstance(value, str) and value in CAUSES else ""
