"""What the store must know of an author's run before another run may ever
read its lines (docs/sessions.md, "What a run may read of earlier runs").

The prepare job says it, because it is trusted and has read the ticket; the
ticket job takes it to the broker with the run's ticket, and the broker opens
the run's words in the session store with its grant. Off until business.yml
says `sessions.run_words: true`: a broker from before it refuses the word.

    facts     each exactly true or it is a no
    powers    what this run holds that must never meet an earlier run's lines
    took_up   the runs whose commits, note or session it starts from: [] for
              a clean start, null when that isn't known

Whether the ticket is owners-only the store knows itself, by its session.
Standard library only.
"""

from __future__ import annotations

import json

from . import openweb
from . import policy as policies
from .github import ForgeRun, GitHubError

__all__ = ["said", "taken_up", "took_up"]


def said(cfg, control, gh, repo: dict, issue: dict, number: int, *, opened: bool, runs: list | None, checked: tuple | None = None) -> str:
    """The word for the broker, as JSON; "" where it is off or there is no
    ticket. `opened`: the lead opened protected files for it. `runs`: the
    runs it takes up, None for not known. `checked`: `openweb.never_lab`'s
    answer, for one who asked it already."""
    if not getattr(cfg, "sessions_run_words", False) or not number:
        return ""
    name = str(repo.get("name") or "")
    never_lab = (checked or openweb.never_lab(cfg, gh, name, number, issue.get("labels")))[0]
    facts = {"author": True, "private": not policies.repo_public(repo), "open": True, "never_lab": never_lab,
             # The control repository holds the reviewer's judge: a run with its protected files open could change it.
             "clear_of_judge": not (opened and name.lower() == cfg.control_repo.lower())}
    powers = [*(["lab"] if openweb.lab_ticket(cfg, issue.get("labels")) else []), *(["file"] if opened else [])]
    return json.dumps({"facts": facts, "powers": powers, "took_up": took_up(cfg, control, runs)}, separators=(",", ":"), sort_keys=True)


def taken_up(inputs: dict, prior: dict | None, note: dict | None, *, carried: bool) -> list | None:
    """The runs this one starts from: the kept work's, or the one whose
    handoff note it has; [] for a first attempt that starts clean. None where
    something of an earlier run reaches it and nothing says whose it is: a fix
    round, commits already on its branch, a later attempt's reasons."""
    if prior:
        return [prior["run"]]
    if inputs["mode"] == "fix":
        return None
    if note:
        return [note["run"]] if note.get("run") else None
    return None if carried or int(inputs.get("attempt") or 0) != 1 or inputs.get("reason") == "restart" else []


def took_up(cfg, control, runs: list | None) -> list | None:
    """Each run with its attempt number, or None when one isn't sure: a run
    that was run again doesn't say which attempt left the work."""
    if runs is None:
        return None
    out = []
    for run in sorted(set(runs)):
        try:
            found = control.workflow_run(cfg.org, cfg.control_repo, run) or {}
        except GitHubError:
            return None
        if (1 if isinstance(found, ForgeRun) else found.get("run_attempt")) != 1:
            return None
        out.append(f"{run}.1")
    return out
