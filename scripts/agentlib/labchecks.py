"""The lab forge's checks on a commit that goes to review (control#2863;
docs/how-it-works.md, "The full suite before review"): what they say.

On 2026-12-17 three of eight changes the reviewer had approved failed the full
suite, and a fourth (control#3706) had a test that could not load in it: each
writer had run its own test file alone, and nothing ran the rest before the
review. With `lab_checks` in projects.yml a commit that passed every check of
the engine's own goes to the lab forge's runners first, as the branch
`candidate/issue-<N>` that the account broker makes there, and is reviewed
once they are green.

Forgejo's words for a job's status (services/actions/commit_status.go) need
care: a SKIPPED job is `success`, "Has been skipped"; a cancelled one is
`failure`, "Has been cancelled"; one no runner takes stays `pending`,
"Waiting to run". So green is `success` and "Successful in ...", for every
required check by name, and nothing else.

Standard library only.
"""

from __future__ import annotations

import json
import re

__all__ = ["judge", "checked", "reasons", "STATES", "WORKFLOW", "CONTEXT_RE"]

WORKFLOW = "Lab checks"
CONTEXT_RE = re.compile(r"Lab checks / (?P<name>.{1,80}) \(push\)")
# green: every one passed. red: one ran and failed. waiting: one has no runner
# yet (or no status). running: all have started, not all are done. stopped: the
# rest are done, and one was cancelled, skipped or otherwise did not run.
STATES = ("green", "red", "waiting", "running", "stopped")


def judge(required, statuses) -> tuple:
    """(one of STATES, the failed checks' names) for the required names, from
    the commit's latest status of each: [{"name", "state", "said"}]."""
    by_name = {str(s.get("name")): s for s in statuses or [] if isinstance(s, dict)}
    words = []
    for name in required:
        found = by_name.get(name)
        state, said = (str(found.get("state") or ""), str(found.get("said") or "")) if found else ("", "")
        if state == "success" and said.startswith("Successful in"):
            words.append((name, "green"))
        elif state in ("failure", "error") and said.startswith("Failing after"):
            words.append((name, "red"))
        elif state == "pending" and said.startswith("Has started running"):
            words.append((name, "running"))
        elif not found or state == "pending":
            words.append((name, "waiting"))
        else:
            words.append((name, "stopped"))
    red = [name for name, word in words if word == "red"]
    if red:
        return "red", red
    for state in ("waiting", "running", "stopped"):
        if any(word == state for _, word in words):
            return state, []
    return ("green", []) if words else ("waiting", [])


def checked(state: str) -> str:
    """The wait's word as a later job may use it: `green`, `red`, or `late`
    for everything else. A job that failed or said nothing is `late`: the
    review goes ahead and its approval is held, never waved through."""
    return state if state in ("green", "red") else "late"


def reasons(failed: str, configured) -> list:
    """The writer's findings for red checks: their names (one line of JSON
    from the waiting job, held to the configured ones) and how to run each."""
    try:
        names = json.loads(failed) if failed else []
    except ValueError:
        names = []
    commands = dict(configured)
    named = [n for n in names if isinstance(n, str) and n in commands] if isinstance(names, list) else []
    said = [f"[new] The full suite failed on these commits before review, in the lab's check \"{n}\". Run it here and make it pass: `{commands[n]}`. "
            "A change that passes its own tests can still break the rest, or fail only beside them." for n in named]
    return said or ["[new] The full suite failed on these commits before review, in the lab. Run the repository's whole test suite here and make it pass."]
