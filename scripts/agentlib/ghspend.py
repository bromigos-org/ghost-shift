"""What each run spent of GitHub's hourly allowances, by job
(docs/shift-doctor.md, "GitHub spend by consumer").

On 2026-12-14 eight scheduled jobs failed on "API rate limit exceeded for
installation" while the tick and the work runs spent the same App
installation's hour, and nothing said who had spent it: each job printed its
own `GitHub calls` line in its own log, and only the tick's Plan step was
written down (the Plan cost ledger). So:

* every process that talks to GitHub adds what it spent to its job's file
  when it ends (`note`, from agentlib/runtime.py `report_github_calls`;
  FILE under RUNNER_TEMP, which the runner empties for each job): one JSON
  line, each budget it spent from (the limit GitHub's answers named), the
  requests that counted and the ones answered 304 (free);
* a job's last step sums its file into the job's output `github_spend`
  (`job_text`: counts only, nothing sensitive, so a job output may carry
  it);
* the run's last job writes one line for the whole run in this repository's
  `GitHub spend` ledger (`line`), with the workflow's own token; the
  session store's run copies it into the store like every ledger
  (agentlib/ledgerstore.py REGISTRY), and the tick's line goes there
  directly too (agentlib/ledgerdirect.py);
* the shift doctor reads the last hour's lines and says who spent each
  budget (`split`, `summary`; agentlib/doctor.py `check_github_spend`).

Counts only: never a token, a URL, a repository or a request's words. Pure
functions but `note` and `read_file`; standard library only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone

__all__ = ["TITLE", "BODY", "FILE", "MONTHS", "APPS", "key_text", "key_of", "WORKFLOWS", "budgets_of", "note", "read_file", "job_text", "parse_job", "line", "entries",
           "consumer", "split", "summary"]

TITLE = "GitHub spend"
BODY = ("What each run of this repository spent of GitHub's hourly allowances, by job: one comment per run, written by the run's "
        "last job (docs/shift-doctor.md, \"GitHub spend by consumer\"). Counts only. The shift doctor reads the last hour of it.")
# The job's file, under RUNNER_TEMP: one JSON line per process.
FILE = "agent-github-spend.jsonl"
MAX_FILE_BYTES = 256 * 1024
# The workflows whose runs write a line: their file names without `.yml`.
WORKFLOWS = ("tick", "schedule", "work", "review")
# How many months back its readers read it (agentlib/ledgerstore.py REGISTRY):
# the doctor reads the last hour, which may begin in the month before.
MONTHS = 2
# How far back the doctor reads: the hour GitHub's allowance is counted over.
HOUR = timedelta(hours=1)
_JOB = re.compile(r"[a-z][a-z0-9_]{0,39}")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# An allowance: the App's word when it is not the fleet's (agentlib/github.py
# `tag_budget`: `schedule`, the scheduled jobs' own App), and GitHub's limit.
_BUDGET = re.compile(r"(?:([a-z]{1,20})@)?([0-9]{1,6}):([0-9]{1,7}):([0-9]{1,7})")
# What the doctor calls each App's allowance.
APPS = {"schedule": "the scheduled jobs' own App's"}
_LINE = re.compile(r"<!-- agent-github-spend ((?:[a-z_]+=[^\s]+ ?)+)-->")


def budgets_of(clients) -> dict:
    """What `clients` (agentlib/github.py CLIENTS and SPENT) spent, by
    allowance: the App's word ('' for the fleet's or a workflow's token) and
    the limit GitHub's answers named (0: no answer named one): {(app, limit):
    {"counted", "free"}}. A client that sent nothing is left out."""
    out: dict = {}
    for client in clients:
        sent = getattr(client, "calls", 0) or 0
        if not sent:
            continue
        limit = ((getattr(client, "rate", None) or {}).get("core") or {}).get("limit") or 0
        free = getattr(client, "not_modified", 0) or 0
        app = getattr(client, "budget", "") or ""
        key = (app if re.fullmatch(r"[a-z]{1,20}", app) else "", int(limit) if isinstance(limit, int) else 0)
        row = out.setdefault(key, {"counted": 0, "free": 0})
        row["counted"] += max(0, sent - free)
        row["free"] += free
    return out


def note(budgets: dict, environ=os.environ) -> bool:
    """Add one process's `budgets` to its job's file (RUNNER_TEMP/FILE),
    inside GitHub Actions only. Never raises: a measurement."""
    temp = str(environ.get("RUNNER_TEMP") or "")
    if environ.get("GITHUB_ACTIONS") != "true" or not temp or not budgets:
        return False
    try:
        rows = [{"app": app, "limit": limit, "counted": row["counted"], "free": row["free"]} for (app, limit), row in sorted(budgets.items())]
        with open(os.path.join(temp, FILE), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"budgets": rows}, separators=(",", ":")) + "\n")
        return True
    except Exception:  # noqa: BLE001 - a measurement
        return False


def read_file(path: str) -> dict:
    """The sum of a job's file, {(app, limit): {"counted", "free"}}; {} when there
    is none or it is out of shape (a line out of shape is skipped)."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        return {}
    out: dict = {}
    for text in raw[:MAX_FILE_BYTES].decode("utf-8", "replace").splitlines():
        try:
            rows = json.loads(text).get("budgets")
        except (ValueError, AttributeError):
            continue
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), int) and not isinstance(row.get(k), bool) and 0 <= row[k] < 10 ** 7
                                                    for k in ("limit", "counted", "free")):
                continue
            app = row.get("app") if isinstance(row.get("app"), str) and re.fullmatch(r"[a-z]{1,20}", row.get("app")) else ""
            into = out.setdefault((app, row["limit"]), {"counted": 0, "free": 0})
            into["counted"] += row["counted"]
            into["free"] += row["free"]
    return out


def job_text(budgets: dict) -> str:
    """A job's spend as its output carries it: `[app@]limit:counted:free` per
    budget, `+` between, the largest first; '' when it spent nothing."""
    rows = sorted(((key, row) for key, row in budgets.items() if row["counted"] or row["free"]), key=lambda kv: (-kv[1]["counted"], kv[0]))
    return "+".join(f"{key[0] + '@' if key[0] else ''}{min(key[1], 999999)}:{min(row['counted'], 9999999)}:{min(row['free'], 9999999)}"
                    for key, row in rows)


def parse_job(text: str) -> dict | None:
    """`job_text` read back, or None when it is not of that shape."""
    if not isinstance(text, str) or not text or len(text) > 400:
        return None
    out: dict = {}
    for part in text.split("+"):
        found = _BUDGET.fullmatch(part)
        if not found:
            return None
        row = out.setdefault((found.group(1) or "", int(found.group(2))), {"counted": 0, "free": 0})
        row["counted"] += int(found.group(3))
        row["free"] += int(found.group(4))
    return out


def line(run: int, attempt: int, workflow: str, schedule: str, jobs: dict, at: datetime) -> str:
    """The run's one line in the ledger: each job's `job_text` (a job that
    spent nothing, or whose output is out of shape, is left out), then the
    same for people. '' when no job spent anything or a field is out of
    shape."""
    if workflow not in WORKFLOWS or not (isinstance(run, int) and run > 0 and isinstance(attempt, int) and attempt > 0):
        return ""
    if schedule and not _NAME.fullmatch(schedule):
        return ""
    kept = {job: parse_job(text) for job, text in sorted(jobs.items()) if _JOB.fullmatch(str(job))}
    kept = {job: found for job, found in kept.items() if found}
    if not kept:
        return ""
    parts = ",".join(f"{job}/{job_text(found)}" for job, found in kept.items())
    stamp = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    words = ", ".join(f"{job} {sum(row['counted'] for row in found.values())}" for job, found in kept.items())
    return (f"<!-- agent-github-spend run={run} attempt={attempt} workflow={workflow} schedule={schedule or '-'} jobs={parts} at={stamp} -->\n"
            f"GitHub calls counted against an allowance in this run: {words}.")


def entries(comments: list, author: str) -> list[dict]:
    """Every well-formed line `author` wrote: {run, attempt, workflow,
    schedule, at, jobs: {job: {(app, limit): {counted, free}}}}, oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _LINE.match(comment.get("body") or "")
        if not found:
            continue
        fields = dict(pair.split("=", 1) for pair in found.group(1).split())
        try:
            at = datetime.strptime(fields["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            run, attempt = int(fields["run"]), int(fields["attempt"])
        except (KeyError, ValueError):
            continue
        if fields.get("workflow") not in WORKFLOWS:
            continue
        jobs = {}
        for part in (fields.get("jobs") or "").split(","):
            job, _, text = part.partition("/")
            spent = parse_job(text) if _JOB.fullmatch(job) else None
            if spent:
                jobs[job] = spent
        if jobs:
            schedule = fields.get("schedule", "-")
            out.append({"run": run, "attempt": attempt, "workflow": fields["workflow"], "schedule": "" if schedule == "-" else schedule,
                        "at": at, "jobs": jobs})
    # One line per run and attempt (a line written twice counts once).
    seen, unique = set(), []
    for entry in sorted(out, key=lambda e: e["at"]):
        if (entry["run"], entry["attempt"]) not in seen:
            seen.add((entry["run"], entry["attempt"]))
            unique.append(entry)
    return unique


def key_text(key: tuple) -> str:
    """An allowance's key as text (a JSON key): `limit`, or `app@limit`."""
    return f"{key[0]}@{key[1]}" if key[0] else str(key[1])


def key_of(text: str) -> tuple | None:
    """`key_text` read back, or None."""
    found = re.fullmatch(r"(?:([a-z]{1,20})@)?([0-9]{1,6})", str(text))
    return (found.group(1) or "", int(found.group(2))) if found else None


def consumer(entry: dict, job: str) -> str:
    """Who spent: the workflow and job, a scheduled run's job by its
    schedule (`schedule shift-doctor/prepare`)."""
    return f"{entry['workflow']}" + (f" {entry['schedule']}" if entry.get("schedule") else "") + f"/{job}"


def split(lines: list[dict], now: datetime, within: timedelta = HOUR) -> dict:
    """The lines of the last `within` (by when each was written), summed:
    {(app, limit): {"counted", "free", "runs", "by": {consumer: counted}}}."""
    since = now - within
    out: dict = {}
    for entry in lines:
        if not since <= entry["at"] <= now + timedelta(minutes=5):
            continue
        for job, spent in entry["jobs"].items():
            for key, row in spent.items():
                into = out.setdefault(key, {"counted": 0, "free": 0, "runs": set(), "by": {}})
                into["counted"] += row["counted"]
                into["free"] += row["free"]
                into["runs"].add(entry["run"])
                who = consumer(entry, job)
                into["by"][who] = into["by"].get(who, 0) + row["counted"]
    for into in out.values():
        into["runs"] = len(into["runs"])
    return out


def summary(found: dict, most: int = 8) -> list[str]:
    """One sentence per budget, the largest first: what was counted against
    it in the hour, by how many runs, and its largest spenders."""
    out = []
    for (app, limit), row in sorted(found.items(), key=lambda kv: -kv[1]["counted"]):
        whose = APPS.get(app, f"the {app} App's") if app else "the"
        budget = f"{whose} {limit:,}/h allowance" if limit else f"{whose} allowance, its limit not named"
        share = f" ({round(100 * row['counted'] / limit)}% of it)" if limit else ""
        top = sorted(row["by"].items(), key=lambda kv: (-kv[1], kv[0]))
        named = ", ".join(f"{who} {count:,}" for who, count in top[:most] if count) or "nothing counted"
        rest = sum(count for _, count in top[most:])
        out.append(f"{row['counted']:,} call(s) counted against {budget}{share} in the last hour, by {row['runs']} run(s), "
                   f"and {row['free']:,} answered 304 (free). Most: {named}" + (f", and {rest:,} by the rest" if rest else "") + ".")
    return out
