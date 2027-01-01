"""Why a scheduled job's last run failed, in one plain line the engine makes
(the Schedules screen's `last_run.reason`, docs/sessions.md "Schedules").

Built only from the run's own record: which job and step of schedule.yml
failed (our workflow's own names), how it ended, and a class matched from its
error lines against FIXED patterns. The error lines themselves never leave
this module: a model's text or a log can carry anything, the reason carries
only the engine's own words. Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["JOBS", "CLASSES", "classify", "reason", "model_reason", "MAX_CHARS"]

MAX_CHARS = 200
# schedule.yml's jobs, by the name GitHub shows, as the store's `failed_step` ids
# (sessions/schedboard.py FAILED_WORDS).
JOBS = {"Fetch the ledgers from the lab": "ledgers", "Prepare": "prepare", "Scan (security)": "scan", "Observe the lab": "observe",
        "Ticket (schedule)": "ticket", "Model": "model", "File the digest and the tickets": "file", "Keep an owners-only digest": "keep"}
# (class, the fixed words, what in an error line says it), the first that matches.
CLASSES = (
    ("allowance", "GitHub's allowance ran out", re.compile(r"(?i)rate limit|no GitHub allowance|allowance ran out")),
    ("token_limit", "the model stopped at the run's token limit", re.compile(r"(?i)run's token limit")),
    ("model", "the model did not answer", re.compile(r"(?i)model did not answer")),
    ("too_large", "an input was too large for the runner", re.compile(r"(?i)argument list too long")),
    ("runner_lost", "the runner was lost", re.compile(r"(?i)lost communication with the server|runner has received a shutdown signal")),
    ("timed_out", "it ran out of its time", re.compile(r"(?i)exceeded the maximum execution time|timed out")),
    ("not_checked", "its start could not be checked", re.compile(r"(?i)start could not be checked")),
)
_ENDED = {"timed_out": "it ran out of its time", "cancelled": "it was cancelled"}


def classify(lines) -> str | None:
    """The fixed words of the first class an error line matches, or None."""
    for line in lines or []:
        for _code, words, pattern in CLASSES:
            if pattern.search(str(line or "")):
                return words
    return None


def _quoted(name: str) -> str:
    """A step's name from our own workflow, held to plain characters."""
    return re.sub(r"[^A-Za-z0-9 '(),.:-]", "", str(name or ""))[:70].strip()


def reason(jobs: list, errors: list | None = None) -> tuple[str | None, str | None]:
    """(the failed job's id, one line) from a run's jobs (GitHub's list, each
    with its steps) and the failed job's error lines; (None, None) when no job
    failed. The line names the job and the step and says the class."""
    failed = next((j for j in jobs or [] if isinstance(j, dict) and j.get("conclusion") in ("failure", "timed_out", "cancelled")), None)
    if failed is None:
        return None, None
    job = JOBS.get(str(failed.get("name") or ""))
    step = next((s.get("name") for s in failed.get("steps") or [] if isinstance(s, dict) and s.get("conclusion") in ("failure", "timed_out", "cancelled")), "")
    where = (f"“{_quoted(step)}” in {_quoted(failed.get('name'))}" if step else _quoted(failed.get("name"))) or "a step"
    why = classify(errors) or _ENDED.get(str(failed.get("conclusion"))) or "an error the engine has no words for"
    return job, f"Failed at {where}: {why}."[:MAX_CHARS]


def model_reason(words: str) -> str:
    """The line for a run whose model did not answer, from the engine's own
    words for it (agentlib/quiet.py `failed_words`)."""
    said = str(words or "").removeprefix("failed: ")
    return f"The model did not answer: {said}."[:MAX_CHARS] if said else "The model did not answer."
