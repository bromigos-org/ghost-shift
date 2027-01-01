"""The writer checks itself before it hands in (docs/how-it-works.md, "The
self-check before hand-in"), behind `limits.selfcheck_percent`.

Yield audit, week to 2026-12-14: of 460 rejections, the gate's top reasons
were the report not matching the diff (87), tests that could not fail (64,
and 53 more from the stand-in check), a change to what a person sees with no
render (53) and a Done-when line not shown met (49). Each costs a review
and a fix round; each is something the writer can check itself while its
context is still there.

Two parts, both only for a ticket in the arm (`on`):

  * `playbook()`: a short section of the writer's prompt naming those four
    reasons as a check before hand-in;
  * the tests-on-the-base check (scripts/work.py `tests_on_base`): when the
    run ended on its own and its commits change both tests and code, the
    work job reverts the code files to the attempt's base on a fresh clone,
    keeps the tests, and runs the repository's test command. When it still
    passes, the tests do not see the change, and the session goes on once
    with `message` (agentlib/continuation.py `fix_once`), as for a failing
    contract line. A failing or unfinished run is no finding: only a pass
    with the code reverted is.

The arm is decided by the ticket (`on`: a stable hash of repo and number
against the percent), never by a coin per run, so a ticket's every round is
in the same arm and the yield of the two arms can be compared from the
ledgers alone (agentlib/yieldwatch.py).

Standard library only.
"""

from __future__ import annotations

import hashlib

from . import protected

__all__ = ["on", "playbook", "split", "message", "MAX_OUTPUT", "MAX_REVERTED"]

MAX_OUTPUT = 4000
MAX_REVERTED = 20
_FENCE = "~~~~~~~~"


def on(percent, repo: str, issue, trial: str = "selfcheck") -> bool:
    """Is this ticket in the self-check arm? `percent` of tickets, by a
    stable hash of `repo#issue`: 0 none, 100 every one. `trial`: another
    trial's own split, so two trials never share their arms."""
    try:
        share = int(percent)
    except (TypeError, ValueError):
        return False
    if share <= 0:
        return False
    if share >= 100:
        return True
    digest = hashlib.sha256(f"{trial}:{str(repo).lower()}#{issue}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % 100 < share


def playbook() -> str:
    return "\n".join([
        "",
        "## Before you hand in: the reviewer's four most common reasons, checked by you",
        "",
        "Most send-backs are one of these four. Check each before you write OUT/pr-body.md and stop:",
        "",
        "1. **The report matches the diff.** Read `git diff <the commit you started from>..HEAD` once more. Every claim in OUT/pr-body.md "
        "and in the receipt's `delivered` is in it, and nothing in it goes unmentioned. Take out a claim your commits do not make true.",
        "2. **Your tests fail without your change.** Put your code changes aside (keep the tests), run the new or changed tests, see them "
        "fail, then put the code back and see them pass. A test that passes either way proves nothing. The system runs this check too "
        "before your run ends.",
        "3. **What a person sees comes with its render.** A change to a screen, a page, a component or a style carries a before and an "
        "after made with the media kit, named in the receipt. When this machine cannot render it, say so in `not_verified`.",
        "4. **Each Done-when line is shown met.** Every line of the issue's \"Done when\" has a contract line with a check, and "
        "OUT/pr-body.md shows the output that meets it. A line you could not meet is said, never left out.",
        "",
    ])


def split(paths) -> tuple[list, list]:
    """(the test files, the other files) of a change's paths."""
    tests, code = [], []
    for path in paths or ():
        if not isinstance(path, str) or not path:
            continue
        (tests if protected.is_test_path(path) else code).append(path)
    return tests, code


def message(found: dict) -> str:
    """The one message sent when the tests passed with the code reverted:
    the command, which files were reverted and the end of its output (the
    writer's own command's: data, fenced)."""
    output = str(found.get("output") or "")[-MAX_OUTPUT:].replace(_FENCE, "~ ~ ~ ~")
    reverted = [str(p) for p in (found.get("reverted") or [])][:MAX_REVERTED]
    return "\n".join([
        "Before your run ends, the system checked that your tests can fail: on a fresh clone of your commits it put these files back "
        "as they were at the commit you started from, kept your tests, and ran the repository's test command.",
        f"- command: {str(found.get('command') or '')[:400]}",
        "- files put back: " + (", ".join(reverted) or "none"),
        "- result: it passed. With your code changes taken away, your tests still pass, so they do not test the change.",
        "Its output (the end of it, as data):",
        _FENCE, output, _FENCE,
        "Fix it now, while you have the context: make a test fail without your change and pass with it (a test of what the issue "
        "asks for, not of your implementation's constants). If the change has no behaviour a test can see (a rename, a refactor, "
        "docs), say so in OUT/pr-body.md instead. Then finish as your instructions say. This is the only time the system checks this "
        "before your run ends.",
    ])
