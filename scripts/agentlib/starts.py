"""Proof that the planner decided a start.

A run of work.yml, review.yml or schedule.yml can be started by anything that
holds a workflow token of this repository with `actions: write`: the tick
(the planner), a work run that hands its work to another account, and the
heartbeat, whose job is only to start the tick. A dispatch made with such a
token arrives as a run started by `github-actions[bot]`, with whatever inputs
the sender chose. So a run started that way proves, in the first step of its
first job, that the planner decided exactly this start, or it stops there.

How. Whoever starts a run for the planner writes the start into the `Runs`
ledger BEFORE the dispatch, as it always did for work and reviews, and now
binds that line to the one dispatch:

    <!-- agent-run kind=start repo=app issue=7 … run=<the tick's run> -->
    <!-- agent-start kind=start workflow=work nonce=<32 hex> inputs=<32 hex> -->
    app#7: start 1 (new), account 1

The second line is the binding: a random nonce, which the run is also given
as its `nonce` input, and a digest of ALL the inputs the run is given. The
first line is the line the planner has always counted; it is unchanged, so
everything that reads the ledger reads it as before.

The started run (scripts/start_check.py) then requires:

  * a line in the ledger with its nonce, for its workflow, written by
    github-actions[bot], and not taken back by a cancel line;
  * that the run that wrote the line checks out (`run_checks_out`): a
    tick.yml run on the default branch, started by the schedule or a
    dispatch, alive when the line was written; for a hand-over or the next
    fix round, the work run for the same repository and issue;
  * that the digest of its own inputs is the one in the line: every input,
    not only the ones that have names in the line;
  * that the line is less than a day old;
  * that it is the first run to use the line: no run of the same workflow
    with the same name, created since the line was written, has a lower
    run id. A re-run of a run keeps its id, so "Re-run all jobs" of the
    run the line was written for still passes; a new dispatch that repeats
    the nonce and the inputs does not.

Writing a ledger line takes `issues: write` in this repository. A token with
`actions: write` alone (the heartbeat's) cannot write one, and cannot make a
line fit other inputs. The tick's own job can write lines: it is the planner.

A run a person in `allowed_actors` started by hand needs no line, as before.
It says so in its summary, and the ledger gets a line that says who.

Nothing here is secret. The nonce is in the ledger and in the run's inputs;
what counts is who can write the line, and that a line is used once.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from . import markers
from .github import ACTIONS_BOT

__all__ = [
    "WORKFLOWS", "Refused", "NoLine", "new_nonce", "inputs_digest", "binding", "stamped", "schedule_start_marker", "records", "run_checks_out",
    "check", "hand_starter", "hand_marker", "record_hand", "START_VALID", "MAX_BOT_ATTEMPTS", "TRANSITION_ENDS",
]

WORKFLOWS = {"work": "work.yml", "review": "review.yml", "schedule": "schedule.yml"}
TICK = "tick.yml"
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_BINDING = re.compile(r"^<!-- agent-start kind=(start|cancel) workflow=(work|review|schedule) nonce=([0-9a-f]{32})(?: inputs=([0-9a-f]{32}))? -->$")
_SCHEDULE_ID = r"[a-z0-9][a-z0-9-]{0,48}"
_SCHEDULE_START = re.compile(rf"\A<!-- agent-schedule-start kind=(start|cancel) id=({_SCHEDULE_ID}) account=([0-9]{{1,3}}) run=([0-9]{{1,15}}) -->")
_HAND = re.compile(r"\A<!-- agent-hand workflow=(work|review|schedule) by=([A-Za-z0-9-]{1,39}) run=([0-9]{1,15}) -->")

# A ledger line is written by a run while that run is alive, give or take
# this much (the two clocks are GitHub's, not ours).
RUN_CLOCK_SLACK = timedelta(minutes=10)
# A start line is good for this long. A run is dispatched within a second of
# its line; the rest is for a run that waits for a runner, and for "Re-run
# all jobs" on the same day.
START_VALID = timedelta(hours=24)
# Runs created this much before a line still count as "since the line": the
# line's time and a run's time come from two of GitHub's clocks.
RUN_SKEW = timedelta(seconds=10)
# A run that a workflow's own token re-runs gets this many attempts in all.
# (A person's re-run is a person's decision.)
MAX_BOT_ATTEMPTS = 3
# The transition. Runs and ticks that were already under way when this was
# merged start runs the old way: a ledger line without a binding, a dispatch
# without a nonce. Until this moment such a start is accepted if its plain
# line fits and is fresh; afterwards a start without a nonce is refused. It
# is a date and not a switch so that it ends by itself.
TRANSITION_ENDS = datetime(2026, 11, 30, 0, 0, 0, tzinfo=timezone.utc)
LEGACY_FRESH = timedelta(minutes=30)
# How many runs of one workflow are looked through for an earlier use of a
# line. GitHub lists at most 1000 for one question; more than that since the
# line was written is refused rather than guessed at.
MAX_RUN_PAGES = 10


class Refused(Exception):
    """Why this run may not go on. The message is for the run's log."""


class NoLine(Refused):
    """The ledger has no line for this start (yet: the caller may look again
    once, in case GitHub has not shown a line that was just written)."""


# ------------------------------------------------------------------ writing

def new_nonce() -> str:
    return secrets.token_hex(16)


def inputs_digest(inputs: dict) -> str:
    """A fingerprint of every input a run is given, except the nonce. An
    input that is empty counts as absent, so it does not matter whether
    GitHub hands an empty optional input on or leaves it out; every value is
    compared as the text it is sent as."""
    plain = {}
    for name, value in (inputs or {}).items():
        text = "" if value is None else str(value).strip()
        if name != "nonce" and text:
            plain[str(name)] = text
    return hashlib.sha256(json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()[:32]


def binding(workflow: str, nonce: str, inputs: dict | None = None, cancel: bool = False) -> str:
    """The second line of a start (or cancel) line in the ledger."""
    if workflow not in WORKFLOWS or not _NONCE.match(nonce or ""):
        raise ValueError("a binding needs a workflow and a nonce")
    if cancel:
        return f"<!-- agent-start kind=cancel workflow={workflow} nonce={nonce} -->"
    return f"<!-- agent-start kind=start workflow={workflow} nonce={nonce} inputs={inputs_digest(inputs or {})} -->"


def stamped(marker: str, workflow: str, nonce: str, inputs: dict | None, note: str, cancel: bool = False) -> str:
    """A whole ledger comment: the line the planner counts, the binding, and
    the words for people."""
    return f"{marker}\n{binding(workflow, nonce, inputs, cancel)}\n{note}"


def schedule_start_marker(schedule_id: str, account: int, run: int = 0, cancel: bool = False) -> str:
    """The start of a schedule run, written by the tick before the dispatch."""
    if not re.fullmatch(_SCHEDULE_ID, schedule_id or ""):
        raise ValueError("not a schedule id")
    return f"<!-- agent-schedule-start kind={'cancel' if cancel else 'start'} id={schedule_id} account={int(account)} run={int(run)} -->"


# ------------------------------------------------------------------ reading

def records(comments: list[dict], author: str = ACTIONS_BOT) -> list[dict]:
    """Every start, hand-over, round and cancel line of the ledger written by
    `author`, oldest first: {workflow, kind, fields, run, at, nonce, inputs}.
    `nonce` and `inputs` are '' for a line without a binding (a line from
    before bindings, or one whose binding does not fit its first line)."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = str(comment.get("body") or "")
        rows = body.replace("\r\n", "\n").split("\n")
        found = None
        work = markers.run_entries([comment], author)
        review = markers.review_starts([comment], author)
        schedule = _SCHEDULE_START.match(body)
        if work and work[0]["kind"] in ("start", "handover", "round", "cancel"):
            entry = work[0]
            found = ("work", entry["kind"], {k: entry[k] for k in ("repo", "issue", "epoch", "mode", "account", "task")}, entry["run"], entry["at"])
        elif review:
            entry = review[0]
            found = ("review", entry["kind"], {k: entry[k] for k in ("repo", "pr", "sha")}, entry["run"], entry["at"])
        elif schedule:
            at = markers.parse_time(comment["created_at"]) if comment.get("created_at") else None
            found = ("schedule", schedule.group(1), {"id": schedule.group(2), "account": int(schedule.group(3))}, int(schedule.group(4)), at)
        if found is None:
            continue
        workflow, kind, fields, run, at = found
        bound = _BINDING.fullmatch(rows[1].strip()) if len(rows) > 1 else None
        # A binding counts only on the line it was written for: the same
        # workflow, and a cancel on a cancel.
        if bound and (bound.group(2) != workflow or (bound.group(1) == "cancel") != (kind == "cancel")):
            bound = None
        out.append({"workflow": workflow, "kind": kind, "fields": fields, "run": run, "at": at,
                    "nonce": bound.group(3) if bound else "", "inputs": (bound.group(4) or "") if bound else ""})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


def run_checks_out(info: dict | None, files: tuple, branch: str, at: datetime | None = None, match=None) -> bool:
    """Was a ledger line written by a run of one of our own workflows, on
    the default branch, started by the schedule or a dispatch, and (for runs
    with inputs) for the thing the line is about? A line by
    github-actions[bot] alone proves little: any workflow file on any branch
    of this repository can write as that account.

    With `at` (when GitHub says the line was written), the line must also
    fall inside the run's lifetime: naming some old run that fits is not
    enough."""
    if not info:
        return False
    if (info.get("path") or "").split("@")[0] not in {f".github/workflows/{name}" for name in files}:
        return False
    if info.get("head_branch") != branch or info.get("event") not in ("schedule", "workflow_dispatch"):
        return False
    if at is not None:
        try:
            if at < markers.parse_time(info["created_at"]) - RUN_CLOCK_SLACK:
                return False
            if info.get("status") == "completed" and at > markers.parse_time(info["updated_at"]) + RUN_CLOCK_SLACK:
                return False
        except (KeyError, TypeError, ValueError):
            return False
    if match is None:
        return True
    parsed = markers.parse_run_name(info.get("display_title") or "")
    return bool(parsed and match(parsed))


def checked_run(gh, org: str, repo: str, run: int, info: dict | None, files: tuple, branch: str,
                at: datetime | None = None, match=None) -> bool:
    if at is not None and info and info.get("status") == "completed" and run_checks_out(info, files, branch, match=match):
        try:
            stale = at > markers.parse_time(info["updated_at"]) + RUN_CLOCK_SLACK
        except (KeyError, TypeError, ValueError):
            stale = False
        refresh = getattr(gh, "refresh_workflow_run", None)
        if stale and refresh is not None:
            info = refresh(org, repo, run)
    return run_checks_out(info, files, branch, at=at, match=match)


# ----------------------------------------------------------------- the check

def _text(inputs: dict, name: str) -> str:
    value = inputs.get(name)
    return "" if value is None else str(value).strip()


def _fits(workflow: str, record: dict, inputs: dict) -> bool:
    """Do the fields a line names say what this run's inputs say? (The
    digest covers every input; this is the part people can read, checked as
    well, and all there is for a line from before bindings.)"""
    fields = record["fields"]
    if workflow == "work":
        same = (fields["repo"] == _text(inputs, "repo") and str(fields["issue"]) == _text(inputs, "issue") and fields["epoch"] == _text(inputs, "epoch")
                and str(fields["account"]) == _text(inputs, "account"))
        # A hand-over or round line names no fingerprint; a start line does.
        return same and (record["kind"] in ("handover", "round") or fields["task"] == _text(inputs, "task_hash"))
    if workflow == "review":
        return fields["repo"] == _text(inputs, "repo") and str(fields["pr"]) == _text(inputs, "pr") and fields["sha"] == _text(inputs, "sha")
    return fields["id"] == _text(inputs, "schedule") and str(fields["account"]) == _text(inputs, "account")


def _line(workflow: str, nonce: str, inputs: dict, found: list[dict], now: datetime) -> tuple[dict, bool]:
    """(the ledger line this run was started with, whether it is a line from
    before bindings), or Refused."""
    mine = [r for r in found if r["workflow"] == workflow]
    if nonce:
        if not _NONCE.match(nonce):
            raise Refused("its `nonce` input is not a nonce")
        lines = [r for r in mine if r["nonce"] == nonce and r["kind"] != "cancel"]
        if not lines:
            raise NoLine("the run ledger has no start line with this run's nonce: the planner did not start it")
        if len(lines) > 1:
            raise Refused("the run ledger has more than one start line with this run's nonce")
        if any(r["nonce"] == nonce and r["kind"] == "cancel" for r in mine):
            raise Refused("the start this run names was taken back (its dispatch was recorded as failed)")
        line = lines[0]
        if not line["inputs"] or line["inputs"] != inputs_digest(inputs) or not _fits(workflow, line, inputs):
            raise Refused("this run's inputs are not the ones its start line was written for")
        return line, False
    if now >= TRANSITION_ENDS:
        raise Refused("it was started by a workflow's own token and names no start (no `nonce` input): the planner did not start it")
    # The transition: a start made the old way by a run that was under way
    # when bindings were introduced. Work and review starts had a plain line
    # then; schedule starts had none, so there is nothing to accept for one.
    lines = [r for r in mine if workflow != "schedule" and not r["nonce"] and r["kind"] != "cancel" and r["at"] is not None and now - r["at"] <= LEGACY_FRESH
             and _fits(workflow, r, inputs)]
    if not lines:
        raise Refused("it was started by a workflow's own token and names no start (no `nonce` input), and the run ledger has no fresh line for it")
    return lines[-1], True


def check(gh, cfg, workflow: str, inputs: dict, run_id: int, now: datetime, attempt: int = 1, rerun_by_bot: bool = False, comments: list[dict] | None = None) -> dict:
    """Was this run, started by a workflow's own token, started by the
    planner? Returns the ledger line that says so (with `legacy` set for a
    line from before bindings); raises Refused otherwise, and GitHubError if
    GitHub does not answer (the caller refuses then too).

    `gh` reads this repository: its issues (the ledger), its workflow runs,
    and which branch is the default one."""
    if workflow not in WORKFLOWS:
        raise Refused("not a workflow that needs a start")
    org, control = cfg.org, cfg.control_repo
    branch = gh.repo(org, control).get("default_branch") or "main"
    me = gh.workflow_run(org, control, run_id) if run_id else None
    if not run_checks_out(me, (WORKFLOWS[workflow],), branch) or me.get("event") != "workflow_dispatch":
        raise Refused(f"it is not a dispatched run of {WORKFLOWS[workflow]} on the default branch")
    if comments is None:
        from . import planner, runtime   # here, not at the top: planner imports this module
        comments = runtime.ledger_comments(gh, cfg, planner.RUNS_TITLE, now)
    line, legacy = _line(workflow, _text(inputs, "nonce"), inputs, records(comments), now)

    # Who wrote the line: the tick, or (a hand-over, or the next fix round)
    # the work run for the same repository and issue.
    writer = gh.workflow_run(org, control, line["run"]) if line["run"] else None
    if line["kind"] in ("handover", "round"):
        fields = line["fields"]
        ok = checked_run(gh, org, control, line["run"], writer, (WORKFLOWS["work"],), branch, at=line["at"],
                            match=lambda p: p["kind"] == "work" and p["repo"] == fields["repo"] and p["issue"] == fields["issue"])
    else:
        ok = checked_run(gh, org, control, line["run"], writer, (TICK,), branch, at=line["at"])
    if not ok:
        raise Refused("its start line was not written by a run of the planner on the default branch")
    if line["at"] is None or now - line["at"] > START_VALID:
        raise Refused(f"its start line is more than {int(START_VALID.total_seconds() // 3600)} hours old; the planner starts the work again if it is still wanted")
    if rerun_by_bot and attempt > MAX_BOT_ATTEMPTS:
        raise Refused(f"this is attempt {attempt} of the run, re-run by a workflow's own token; such a run gets {MAX_BOT_ATTEMPTS} attempts")

    # First use wins. A run's name is made of its inputs, so a run that used
    # this line has this run's name; one with a lower id was there first.
    since = markers.iso(line["at"] - RUN_SKEW)
    runs, whole = gh.workflow_runs_since(org, control, WORKFLOWS[workflow], since, MAX_RUN_PAGES)
    if not whole:
        raise Refused("too many runs since its start line was written to tell whether the line was already used")
    name = me.get("display_title") or ""
    earlier = sorted(int(r["id"]) for r in runs if r.get("display_title") == name and str(r.get("id", "")).isdigit() and int(r["id"]) < int(run_id))
    if not name or earlier:
        raise Refused(f"its start line was already used by run {earlier[0]}: one start, one run" if earlier else "this run has no name to compare")
    return {**line, "legacy": legacy}


# -------------------------------------------------------------- by a person

def hand_starter(cfg, actor: str) -> str | None:
    """The person who started this run by hand, if one did: a login in
    `allowed_actors`. (Who re-ran it does not change who started it.)"""
    return actor if actor and actor in set(cfg.allowed_actors) else None


def hand_marker(workflow: str, login: str, run: int) -> str:
    if workflow not in WORKFLOWS or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login or ""):
        raise ValueError("a hand line needs a workflow and a login")
    return f"<!-- agent-hand workflow={workflow} by={login} run={int(run)} -->"


def record_hand(gh, cfg, workflow: str, title: str, login: str, run: int, now: datetime, comments: list[dict] | None = None) -> bool:
    """Write into the run ledger that a person started this run by hand.
    Once per run: a re-run adds nothing. True if a line was written. `gh`
    needs `issues: write` here."""
    from . import planner, runtime
    if comments is None:
        comments = runtime.ledger_comments(gh, cfg, planner.RUNS_TITLE, now)
    for comment in comments:
        match = _HAND.match(str(comment.get("body") or "")) if (comment.get("user") or {}).get("login") == ACTIONS_BOT else None
        if match and int(match.group(3)) == int(run):
            return False
    issue = runtime.state_issue(gh, cfg, planner.RUNS_TITLE, markers.RUNS_BODY, when=now)
    gh.comment(cfg.org, cfg.control_repo, issue["number"], f"{hand_marker(workflow, login, run)}\n{title}: started by hand by {login}, not by the planner")
    return True
