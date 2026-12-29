"""What runs at GitHub on its copy of a repository that lives on the lab forge
(docs/shift-doctor.md `red_at_github`).

A repository that moved is read from the forge alone, but its images, packages,
deploys and releases are still made at GitHub: the copy's push to the default
branch starts them, or the clock there, or a release step. A landing's checks
on the forge say nothing of those runs, so a red one would be nobody's.

`look` reads one repository's copy and tells two things of each workflow there:

* it is red: its newest result that counts is a failure, and the fault isn't
  GitHub's own (`not_ours`: no machine took the job, the runner lost contact,
  billing). `red_default`'s rule: what fails on the schedule is a line of its
  own, and a push ends it only when it ran what failed (doctor.mended). A
  skipped or cancelled run is no result, and a failure of a trigger the
  workflow no longer has counts no more;
* it publishes something and didn't start for what landed an hour ago or more.

It asks GitHub what GitHub alone knows, and the files where the repository
lives (`text_of`). Every error is the caller's: nothing here guesses.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import controlpaths
from . import doctor as rules
from .timestamps import parse_time

__all__ = ["look", "not_ours", "touches", "DAYS", "UNSTARTED_MINUTES"]

DAYS = 32                      # a monthly run that failed counts until the next one
UNSTARTED_MINUTES = 60         # the copy is a minute behind the landing, and GitHub starts a run within minutes of it
RED = ("failure", "timed_out", "startup_failure")
NO_RESULT = ("cancelled", "stale", "skipped", "neutral", "action_required")
MAX_PAGES = 3                  # of each kind of failure, 100 a page
MAX_JUDGED = 3                 # a workflow's failed runs whose jobs are read, newest first
MAX_FILES = 300                # as many as GitHub names in a comparison
MAX_PATHS = 20
ISSUE_LABEL = "main-broken"    # the issue a repository's own watch keeps at GitHub

# GitHub's own words, on a job no code of ours failed.
_NOT_OURS = re.compile(r"lost communication with the server|The runner has received a shutdown signal|was not acquired by Runner|"
                       r"The job was not started because|no enabled runners online|has encountered an internal error", re.I)


def _when(run: dict) -> tuple:
    return str(run.get("created_at") or ""), int(run.get("id") or 0)


def not_ours(job: dict, notes: list) -> bool:
    """Is this failed job GitHub's own fault, by what GitHub wrote on it? One that never had a machine and says nothing is; one
    that was refused by a rule of ours (an environment, a permission) says so and isn't."""
    said = [str(note.get("message") or "") for note in notes if isinstance(note, dict)]
    if any(_NOT_OURS.search(text) for text in said):
        return True
    return not said and not job.get("steps") and not job.get("runner_name")


def touches(push: dict, files: list) -> bool:
    """Does a push that changed these files start a workflow whose `on.push` is this?"""
    if push.get("paths"):
        return any(rules._matches(push["paths"], name) for name in files)
    if push.get("paths-ignore"):
        return any(not rules._matches(push["paths-ignore"], name) for name in files)
    return True


def _counts(run: dict, triggers: dict | None, publishing: bool) -> bool:
    """A failure somebody has to hear of: of a push, the clock or another workflow's end, and of a start by one of our own steps
    (a release). A run a person started by hand is that person's to read."""
    event = run.get("event")
    if run.get("conclusion") not in RED or (triggers is not None and event not in triggers):
        return False
    who = str((run.get("triggering_actor") or run.get("actor") or {}).get("login") or "")
    return event in ("push", "schedule", "workflow_run") or (event == "workflow_dispatch" and publishing and who.endswith("[bot]"))


def look(ask, branch: str, text_of, now: datetime, green: list | None = None) -> list[dict]:
    """[{kind: `red`, `github` (red, by GitHub's own fault) or `unstarted`, workflow (its file), name, ...}], one a workflow at
    most, or two when it is red both on its schedule (`timed`) and otherwise, in other jobs.
    `ask(address, **query)`: GitHub's answer about this repository. `text_of(path)`: that file on the default branch, or None.
    `green` gets (file, timed) of those with no failure that stands."""
    green = [] if green is None else green
    stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731

    def runs(address: str, **query) -> list:
        return [r for r in (ask(address, branch=branch, **query) or {}).get("workflow_runs") or [] if isinstance(r, dict)]

    newest, failed = runs("actions/runs", per_page=100), {}
    for status in RED:
        for page in range(1, MAX_PAGES + 1):
            found = runs("actions/runs", status=status, created=f">={stamp(now - timedelta(days=DAYS))}", per_page=100, page=page)
            for run in found:
                failed.setdefault(run.get("workflow_id"), {})[run.get("id")] = run
            if len(found) < 100:
                break
    out, landed, compared = [], None, {}
    for flow in (ask("actions/workflows", per_page=100) or {}).get("workflows") or []:
        which, path, name = flow.get("id"), str(flow.get("path") or ""), str(flow.get("name") or flow.get("path") or "")
        publishing = rules.publishing(name, path)
        if flow.get("state") != "active" or not controlpaths.workflow_file(path):
            continue
        if not failed.get(which) and not publishing:
            green += [(path, False), (path, True)]
            continue
        text = text_of(path)
        if text is None:
            continue                  # not on the default branch any more: no run there can make it good
        triggers = rules.workflow_triggers(text)
        item = {"workflow": path, "name": name[:120]}
        found = {}
        for timed in (False, True):
            red = _red(ask, runs, [r for r in failed.get(which, {}).values() if _counts(r, triggers, publishing) and (r.get("event") == "schedule") is timed],
                       [r for r in newest if r.get("workflow_id") == which], which, timed)
            if red:
                found[timed] = red
            else:
                green.append((path, timed))
        if len(found) == 2:                    # one fault on both lines: the older one tells it
            jobs = [found[timed]["failed"] and {rules.job_family(job) for job in found[timed]["failed"]} for timed in (False, True)]
            if all(jobs) and (jobs[0] <= jobs[1] or jobs[1] <= jobs[0]):
                del found[found[False]["since"] <= found[True]["since"]]
        out += [{**item, **red} for red in found.values()]
        if found:
            continue
        if not publishing or triggers is None or not rules.runs_on_push(triggers, branch):
            continue
        if landed is None:
            rows = ask("commits", sha=branch, until=stamp(now - timedelta(minutes=UNSTARTED_MINUTES)), per_page=1) or []
            landed = str(rows[0].get("sha") or "") if rows else ""
        if not landed:
            continue
        last = next((r for of in (newest, None) for r in sorted(of if of is not None else runs(f"actions/workflows/{which}/runs", per_page=20), key=_when, reverse=True)
                     if r.get("workflow_id") == which and r.get("conclusion") not in ("cancelled", "stale")), None)
        base = str((last or {}).get("head_sha") or "")
        if not base or base == landed:
            continue
        if base not in compared:
            compared[base] = ask(f"compare/{base}...{landed}") or {}
        gap = compared[base]
        if gap.get("status") != "ahead":
            continue                  # that run was for a later commit
        files, push = _names(gap), triggers.get("push") or {}
        file = next((f for f in files if touches(push, [f])), "")
        if not file and len(gap.get("files") or []) >= MAX_FILES:
            file = _touching(ask, push, landed, str(last.get("created_at") or ""))
        filtered = bool(push.get("paths") or push.get("paths-ignore"))
        if file or not filtered:
            commits = gap.get("commits") or [{}]
            out.append({**item, "kind": "unstarted", "sha": landed, "since": str(((commits[0].get("commit") or {}).get("committer") or {}).get("date") or ""),
                        "last_sha": base, "url": str(last.get("html_url") or ""), "at": str(last.get("created_at") or ""), "file": file if filtered else ""})
    if any(item["kind"] == "red" for item in out):
        issues = ask("issues", labels=ISSUE_LABEL, state="open", per_page=5) or []
        for item in out:
            issue = next((i for i in issues if item["kind"] == "red" and item["url"] and f"{item['url']})" in str(i.get("body") or "")), None)
            if issue:
                item["issue"] = {"number": issue.get("number"), "url": issue.get("html_url")}
    return out


def _names(of: dict) -> list:
    return [str(f[key]) for f in of.get("files") or [] for key in ("filename", "previous_filename") if f.get(key)]


def _touching(ask, push: dict, landed: str, since: str) -> str:
    """A file of a workflow's `paths` that changed since its last run, when so many did that GitHub's comparison ends before the
    last one (a workflow that is quiet for weeks): the newest commit under each path is looked at instead. '' when none shows."""
    for pattern in [p for p in push.get("paths") or [] if not p.startswith("!")][:MAX_PATHS]:
        literal = re.split(r"[*?+\[]", pattern)[0]
        folder = literal if literal == pattern else literal.rpartition("/")[0]
        for row in (ask("commits", sha=landed, path=folder, since=since, per_page=1) or []) if folder else ():
            file = next((f for f in _names(ask(f"commits/{row['sha']}") or {}) if touches(push, [f])), "")
            if file:
                return file
    return ""


def _red(ask, runs, failures: list, newest: list, which, timed: bool) -> dict | None:
    """What stands of one line of a workflow's failures, its scheduled ones (`timed`) or the others, or None when it was made good."""
    if not failures:
        return None
    kinds = ("schedule", "workflow_dispatch") if timed else ("push", "workflow_run", "workflow_dispatch")
    passes = [r for r in newest if r.get("conclusion") == "success" and r.get("event") in kinds]
    # The newest hundred of the whole branch may hold none of its passes: then each kind is asked for by what it is.
    if not passes or max(map(_when, passes)) < max(map(_when, failures)):
        passes += [r for kind in kinds for r in runs(f"actions/workflows/{which}/runs", status="success", event=kind, per_page=1)]
    good = max(map(_when, passes), default=("", 0))
    stands = sorted((r for r in failures if _when(r) > good), key=_when, reverse=True)
    if not stands:
        return None
    told = [(0, "github", [])]
    for place, candidate in enumerate(stands[:MAX_JUDGED]):
        failed = _failed_jobs(ask, candidate)
        if failed is not None:
            told = [(place, "red", failed), *(told if place else [])]
            break
    pushes = 0
    for place, kind, names in told:
        run = stands[place]
        if timed:
            repaired, pushes = _mended(ask, runs, stands[place:], which)
            if repaired:
                continue
        return {"kind": kind, "timed": timed, "event": str(run.get("event") or ""), "conclusion": str(run.get("conclusion") or ""), "sha": str(run.get("head_sha") or ""),
                "url": str(run.get("html_url") or ""), "at": str(run.get("updated_at") or run.get("created_at") or ""), "runs": len(stands),
                "run_id": run.get("id"), "failed_at": str(run.get("created_at") or ""), "pushes": pushes,
                "since": str(stands[-1].get("updated_at") or stands[-1].get("created_at") or ""), "passed": good[0], "failed": names}
    return None


def _mended(ask, runs, stretch: list, which) -> tuple[bool, int]:
    """`doctor.mended`, of what GitHub says. What it can't tell is an error, for no answer is no repair and no failure either."""
    since = str(stretch[min(1, len(stretch) - 1)].get("created_at") or "")
    repaired, passed = rules.mended(stretch, runs(f"actions/workflows/{which}/runs", event="push", created=f">={since}", per_page=100), lambda run: _jobs(ask, run))
    if repaired is None:
        raise ValueError(f"a push of workflow {which} names no jobs")
    return repaired, passed


def _jobs(ask, run: dict) -> list:
    return [j for j in (ask(f"actions/runs/{int(run['id'])}/jobs", filter="latest", per_page=100) or {}).get("jobs") or [] if isinstance(j, dict)]


def _failed_jobs(ask, run: dict) -> list | None:
    """The names of a failed run's failed jobs; None when every one of them is GitHub's own fault. A run without a job is ours:
    GitHub refused its file."""
    jobs = _jobs(ask, run)
    bad = [j for j in jobs if j.get("conclusion") in RED] or [j for j in jobs if j.get("conclusion") == "cancelled"]
    for job in bad:
        if not not_ours(job, ask(f"check-runs/{int(job['id'])}/annotations", per_page=100) or []):
            return [str(j.get("name") or "")[:120] for j in bad]
    return None if bad else []
