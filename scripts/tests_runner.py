"""Which runner runs this repository's unit tests: business.yml's
`runners.tests`, when it names one (docs/new-business.md, "CI's limits").

ci.yml's first job, `pool`, runs this and hands its answer to both suites,
which run on it; an empty answer leaves them on the runner the workflow's
variables give (CI_RUNNER, the lab's shared label), as before. So a business
whose own lane is too small for the suites names a lab pool in its checked-in
business.yml, not in a repository variable set by hand (2026-12-18: the
sandbox's lane, 1.5 GiB and one worker, took 2,300 to 2,900 s and ran past
its limits; the lab's CI pool takes 3 to 6 minutes).

Only for a private repository (a public one's tests run on GitHub's runners),
never on a merge queue's branch (it has runners of its own), and only a label
of runner characters. It chooses only what a change to the workflow itself
could: in a private repository a pull request's author already runs code on
its runners, and both the file and this script are checked in, reviewed like
any other change. Anything else, or a file it cannot read, is no answer:
this job must never be why the suites do not run. Prints `runner=<label>`
for $GITHUB_OUTPUT and one line saying why. Standard library only.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import miniyaml  # noqa: E402

RUNNER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def choose(text: str | None, private: bool, ref: str, event: str = "") -> tuple[str, str]:
    """(label or '', why)."""
    if not private:
        return "", "a public repository: GitHub's runners, as the workflow says"
    if event == "merge_group" or ref.startswith(("refs/heads/merge-queue/", "refs/heads/gh-readonly-queue/")):
        return "", "a merge queue's branch: its own runners, as the workflow says"
    if text is None:
        return "", "no business.yml here: the workflow's runner"
    try:
        data = miniyaml.loads(text)
    except Exception as error:  # noqa: BLE001 - never the reason the suites do not run
        return "", f"business.yml did not read ({type(error).__name__}): the workflow's runner"
    runners = data.get("runners") if isinstance(data, dict) else None
    label = runners.get("tests") if isinstance(runners, dict) else None
    if label is None:
        return "", "business.yml names no `runners.tests`: the workflow's runner"
    if not isinstance(label, str) or not RUNNER_RE.fullmatch(label):
        return "", "business.yml's `runners.tests` is not a runner label: the workflow's runner"
    return label, f"business.yml's `runners.tests`: {label}"


def main(path: str = "business.yml") -> int:
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError):
        text = None
    label, why = choose(text, os.environ.get("PRIVATE_REPOSITORY") == "true", os.environ.get("GITHUB_REF", ""), os.environ.get("EVENT", ""))
    print(f"runner={label}")
    print(why, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
