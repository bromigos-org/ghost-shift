"""A job's log on the lab forge, read for what GitHub gives as annotations
and steps (agentlib/forgelogs.py reads the log; docs/forgejo.md "Job logs").

Forgejo has no annotations and no step list in its API, but its runner keeps
both in the log, every line after its own timestamp (runner 13.3.0, proven by
lab-infra helm/forgejo/tests/log_layout_proof.py, which runs before a runner
or Forgejo version moves):

    <timestamp> ⭐ Run Main <step>           a step starts (its name, or its command)
    <timestamp>   ❗  ::error::<message>      the runner read an error line
    <timestamp> ::error::<message>           the job's own line, as printed
    <timestamp> ⚙️ [runner]: RUN exit status <n>
    <timestamp> 🏁  Job succeeded | Job failed

Everything here is untrusted text: what a job printed. A model's job can print
any of these lines itself, so a caller may make a finding or a ticket of what
is read here, never a decision (no retry, merge, pin or release on its word),
and quotes it short, after the sanitizer and the secret masks.

A log that is cut (its start missing), absent or unreadable is
`known: False`: "not known", never "no error". An unfinished log (no
"Job succeeded | Job failed" line: the job died, or is still running) is
`known: True` with an empty `outcome`: what it holds so far is read, but it
says nothing of how the job ended, so a caller that needs a finished job must
check `outcome` too (forgechecks.py `job_said` does).

Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Read", "read", "ERROR_MOST"]

ERROR_MOST = 20
_LINE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z) (.*)$")
_STEP = re.compile(r"^⭐ Run Main (\S.*)$")
_RUNNER_ERROR = re.compile(r"^\s*❗\s+::error(?: [^:]*)?::(.*)$")
_OWN_ERROR = re.compile(r"^::error(?: [^:]*)?::(.*)$")
_EXIT = re.compile(r"^⚙️ \[runner\]: RUN exit status ([0-9]+)$")
_END = re.compile(r"^🏁\s+Job (succeeded|failed)$")
_NOTICE = re.compile(r"^::notice title=([A-Za-z0-9._-]{1,40})::(.*)$")
_EXIT_CODE_LINE = re.compile(r"^Process completed with exit code [0-9]+\.?$")


@dataclass
class Read:
    known: bool                 # False: cut, empty or not this runner's shape: nothing below is evidence (an unfinished log is True, outcome "")
    outcome: str = ""           # succeeded | failed | "" (no end line: died, or cut)
    steps: list = field(default_factory=list)       # step names in order
    failed_step: str = ""       # the step that exited non-zero, or the last one of a failed job
    errors: list = field(default_factory=list)      # error messages, first ones first, at most ERROR_MOST
    notices: dict = field(default_factory=dict)     # title -> its last message


def read(text: str, cut: bool = False) -> Read:
    """What the log says. `cut`: its start is missing (the reader's `cut`), so
    nothing it lacks can be taken as absent: known is False."""
    if not isinstance(text, str) or not text.strip() or cut:
        return Read(known=False)
    out = Read(known=True)
    step, exited = "", ""
    own: list = []
    shaped = 0
    for raw in text.splitlines():
        found = _LINE.match(raw)
        if not found:
            continue                       # a line the runner did not stamp: the job's own wrapped output
        shaped += 1
        body = found.group(2)
        if (match := _STEP.match(body)) is not None:
            step = match.group(1).strip()[:120]
            out.steps.append(step)
        elif (match := _RUNNER_ERROR.match(body)) is not None:
            message = match.group(1).strip()
            if message and not _EXIT_CODE_LINE.match(message) and len(out.errors) < ERROR_MOST and message not in out.errors:
                out.errors.append(message[:500])
        elif (match := _OWN_ERROR.match(body)) is not None:
            own.append(match.group(1).strip())
        elif (match := _EXIT.match(body)) is not None:
            if match.group(1) != "0" and not exited:
                exited = step
        elif (match := _END.match(body)) is not None:
            out.outcome = match.group(1)
        elif (match := _NOTICE.match(body)) is not None:
            out.notices[match.group(1)] = match.group(2)[:2000]
    if not shaped:
        return Read(known=False)           # not a forge job's log at all
    if not out.errors:
        # The runner read none (an older runner, or it stopped first): the job's own lines.
        for message in own:
            if message and not _EXIT_CODE_LINE.match(message) and len(out.errors) < ERROR_MOST and message not in out.errors:
                out.errors.append(message[:500])
    if out.outcome == "failed":
        out.failed_step = exited or (out.steps[-1] if out.steps else "")
    return out
