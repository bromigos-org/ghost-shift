"""How long a job of .github/workflows/tick.yml may take. The file has one limit for two kinds of run: a tick's, which Plan and Act
fit themselves into, and that of a run that only moves a repository's tickets (input `way_back`)."""
import os
import re

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "tick.yml")
SAID = re.compile(r"\$\{\{ inputs\.way_back && ([0-9]+) \|\| ([0-9]+) \}\}")


def limits(said: str) -> tuple:
    """(a tick's minutes, a tickets run's) of what the job's `timeout-minutes` says. Any other form fails."""
    found = SAID.fullmatch(said)
    if not found:
        raise AssertionError(f"tick.yml's job says its time limit in a form this doesn't know: {said}")
    return int(found.group(2)), int(found.group(1))


def of_file() -> tuple:
    with open(PATH, encoding="utf-8") as handle:
        job = handle.read().split("\n  tick:\n", 1)[1].split("\n    steps:\n", 1)[0]
    (said,) = re.findall(r"(?m)^    timeout-minutes: (.*)$", job)
    return limits(said)
