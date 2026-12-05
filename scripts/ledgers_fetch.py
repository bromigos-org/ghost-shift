#!/usr/bin/env python3
"""The tick's step for the engine's ledgers in the store, when
`accounts.source` is `broker` (docs/sessions.md, "The ledgers in the store";
the related change, slices 1b and 2):

    python3 scripts/ledgers_fetch.py fetch "$RUNNER_TEMP/ledgers.json"

Before the plan: asks the account broker, for each ledger the store keeps
(agentlib/ledgerstore.py REGISTRY: Runs, Reviews, Accounts and the rest), for
the months its readers read (the Accounts ledger's last ACCOUNTS_DAYS only) (`POST
/v1/sessions/ledger/read`, whole lines, in pages) and the store's last
complete copy of that ledger's mirror (`check.complete`: when, and the
newest comment id it held), and leaves them in one file for the plan step
(`scripts/plan.py --ledgers`). Plan takes each ledger's store lines up to
that copy's watermark and only the mirror's tail after it from GitHub, or
the whole ledger from GitHub when its part is missing, has no complete copy,
or one older than two ticks (agentlib/ledgerread.py). Every line is held to
the planner's checks either way: nothing in the file is trusted more than
the mirror's comments.

It proves what it is the way the lead's steps do: an identity token GitHub
signs for this job, made out to the broker, which the broker pins to the
tick's workflow file on the default branch, in the `agents` environment
(docs/security.md). It holds no GitHub token of any kind.

A line the store refuses (its screen, or its limit) is not in the store: the
session store's run notes it in the store's own ledger of such lines
(agentlib/ledgerstore.py REFUSED_LEDGER) before it counts a copy complete
without it. That ledger is read last, after every part (so a copy a part
names never omits a line it does not list), and each part's last complete
copy carries its ledger's noted lines (`complete.refused`), which every
reader reads alone from GitHub; when it cannot be read, `complete.refused`
is None and the readers take no part's copy (the related change).

It never fails the tick: a ledger that cannot be fetched is one warning and
no part for it (Plan reads that one from GitHub); nothing at all fetched is
no file. With `accounts.source: github-secrets` there is no broker: it does
nothing, and the step is not in that form of tick.yml
(scripts/account_source.py).

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import urllib.request
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, ledgerstore, markers, prompts, runtime  # noqa: E402

# One page's answer at most, the lines asked for a page (fewer for the
# Reviews ledger, whose lines carry the reviewers' reasons), the pages at most
# a ledger, and the file at most (scripts/plan.py MAX_LEDGERS_FILE_BYTES).
MAX_PAGE_BYTES = 8 * 1024 * 1024
PAGE_LINES = {"reviews": 400}   # every other ledger: 1000 a page
MAX_PAGES = 40
MAX_FILE_BYTES = 96 * 1024 * 1024
OLDER_BROKER = (404, 405)


class NotDone(Exception):
    """Why the step left no file, or no part for a ledger. For the run's log; never a token."""


def _broker(cfg) -> str:
    if cfg.accounts_source != "broker":
        return ""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    here, expected = runtime.env("GITHUB_REPOSITORY"), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    return broker


def _identity(broker: str) -> str:
    """A fresh identity token for the broker (it takes each once)."""
    try:
        return brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None


def _page(broker: str, ledger: str, months: list, after: int, since: str | None) -> dict:
    """One page of a ledger's lines, with a fresh identity token (the broker takes each once)."""
    identity = _identity(broker)
    ask = {"schema": 1, "ledger": ledger, "months": months, "after": after, "limit": PAGE_LINES.get(ledger, 1000), **({"since": since} if since else {})}
    request = urllib.request.Request(f"{broker}/v1/sessions/ledger/read", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-ledgers-fetch"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_PAGE_BYTES, timeout=60)
    except OSError as error:
        raise NotDone(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status in OLDER_BROKER or (status == 502 and "older" in str((answer or {}).get("error") or "")):
        raise NotDone(f"the account broker or the session store is older than this workflow: no ledger route yet (it answered {status})")
    if status == 400:
        raise NotDone("the store does not keep this ledger yet (it answered 400): an older store")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1 or not isinstance(answer.get("lines"), list):
        raise NotDone({403: "the account broker refused this job's identity", 503: "the session store, or its writer token, is not there right now"}.get(
            status, f"the account broker answered {status}"))
    return answer


def fetch_ledger(broker: str, ledger: str, now) -> dict:
    """One ledger's part of the file: its lines and the store's last complete copy."""
    months = ledgerstore.months_back(now, ledgerstore.months_of(ledger))
    since = markers.iso(now - timedelta(days=ledgerstore.WINDOW_DAYS)) if ledger in ledgerstore.WINDOWED else None
    lines, after, check = [], 0, None
    for _ in range(MAX_PAGES):
        answer = _page(broker, ledger, months, after, since)
        check = answer.get("check") if isinstance(answer.get("check"), dict) else check
        lines += [line for line in answer["lines"] if isinstance(line, dict)]
        after = answer.get("next")
        if not answer.get("more") or not answer["lines"]:
            break
        if not isinstance(after, int) or isinstance(after, bool):
            raise NotDone("the store's answer is not one this workflow reads")
    else:
        raise NotDone(f"the store holds more lines than {MAX_PAGES} pages take")
    return {"schema": 1, "ledger": ledger, "months": months, "fetched_at": markers.iso(now), **({"since": since} if since else {}),
            "lines": lines, "complete": (check or {}).get("complete")}


# The runs a ledger line names (its writer, and the runs it is about), and how
# far back the doctor's arch check reads work and review runs' jobs.
_RUN_NAMED = re.compile(r"\b(?:run|work|parked|gone)=([1-9][0-9]{0,14})\b")
RUN_IDS_A_READ = 2000
JOBS_HOURS = 25


def fetch_runs(broker: str, repo: str, parts: dict, now, with_jobs: bool) -> dict:
    """The control repository's completed runs the store keeps (the related change
    follow-up): every run a fetched ledger line names, and with `with_jobs`
    (a full fetch: the tick's, a schedule run's) the last JOBS_HOURS' runs
    with their jobs, for the doctor. {repo, records, jobs}."""
    ids = sorted({int(m) for part in parts.values() for line in part.get("lines") or [] if isinstance(line, dict)
                  for m in _RUN_NAMED.findall(str(line.get("body") or ""))})
    records, jobs = {}, {}
    for at in range(0, len(ids), RUN_IDS_A_READ):
        answer = _read(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": repo, "ids": ids[at:at + RUN_IDS_A_READ]})
        for record in answer.get("runs") or []:
            if isinstance(record, dict) and isinstance(record.get("id"), int):
                records[record["id"]] = record
    if with_jobs:
        after = 0
        for _ in range(MAX_PAGES):
            answer = _read(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": repo, "since": markers.iso(now - timedelta(hours=JOBS_HOURS)),
                                                             "after": after, "limit": 1000, "jobs": True})
            for record in answer.get("runs") or []:
                if isinstance(record, dict) and isinstance(record.get("id"), int):
                    records[record["id"]] = record
            jobs.update({k: v for k, v in (answer.get("jobs") or {}).items() if isinstance(v, dict)})
            after = answer.get("next")
            if not answer.get("more") or not isinstance(after, int):
                break
    return {"repo": repo, "records": [records[i] for i in sorted(records)], "jobs": jobs}


def _read(broker: str, path: str, ask: dict) -> dict:
    """One read of the store's runs, with a fresh identity token."""
    identity = _identity(broker)
    request = urllib.request.Request(f"{broker}{path}", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-ledgers-fetch"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_PAGE_BYTES, timeout=60)
    except OSError as error:
        raise NotDone(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise NotDone(f"the store's runs could not be read (the account broker answered {status})")
    return answer


def attach_refused(broker: str, parts: dict, now) -> str:
    """Each part's last complete copy with the lines of its ledger the store
    refuses (`complete.refused`: [{id, issue, month, at, why}]), from the
    store's own ledger of them, read after the parts: a copy is counted
    complete without a line only once that line is noted there. When it
    cannot be read, every copy's `refused` is None: its readers do not take
    the copy. A few words for the step's line."""
    try:
        noted = ledgerstore.refused_entries(fetch_ledger(broker, ledgerstore.REFUSED_LEDGER, now)["lines"])
    except NotDone as error:
        print(f"::warning::the lines the store refuses were not fetched; no ledger's copy is read from the store: {prompts.one_line(str(error), 400)}")
        noted = None
    for name, part in parts.items():
        if isinstance(part.get("complete"), dict):
            part["complete"] = dict(part["complete"], refused=None if noted is None else noted.get(name, []))
    if noted is None:
        return "the lines the store refuses: not fetched"
    count = sum(len(noted.get(name, [])) for name in parts)
    return f"{count} line(s) the store refuses, read from GitHub" if count else "no line the store refuses"


def fetch(path: str, only: tuple = ()) -> str:
    """Leave each ledger's store lines and last complete copy in `path`
    (with `only`, those ledgers alone: a start check needs the Runs ledger),
    naming this run and this job, so the job it is handed to can tell it is
    its own run's (agentlib/ledgerread.py `use_file`). One sentence; a
    warning per ledger not fetched."""
    cfg = config.load()
    broker = _broker(cfg)
    if not broker:
        return "There is no account broker to ask (accounts.source or AGENT_BROKER_URL): Plan reads the ledgers from GitHub."
    if not path:
        raise NotDone("no file was named")
    now = runtime.now()
    parts, said = {}, []
    for ledger, title in ledgerstore.LEDGERS.items():
        if only and ledger not in only:
            continue
        try:
            part = parts[ledger] = fetch_ledger(broker, ledger, now)
        except NotDone as error:
            print(f"::warning::the {title} ledger was not fetched from the store; Plan reads it from GitHub: {prompts.one_line(str(error), 400)}")
            said.append(f"{title}: not fetched")
            continue
        complete = part["complete"]
        said.append(f"{title}: {len(part['lines'])} line(s)" + (f", complete to comment {complete.get('watermark')} at {complete.get('at')}"
                                                                 if isinstance(complete, dict) else ", no complete copy yet"))
    if not parts:
        raise NotDone("no ledger could be fetched (" + "; ".join(said) + ")")
    said.append(attach_refused(broker, parts, now))
    # The completed runs those lines name, kept once in the store: the run checks answer from them.
    runs = None
    try:
        runs = fetch_runs(broker, cfg.control_repo, parts, now, with_jobs=not only)
        said.append(f"{len(runs['records'])} completed run(s) kept once" + (f", {len(runs['jobs'])} with their jobs" if runs["jobs"] else ""))
    except NotDone as error:
        print(f"::warning::the runs kept once were not fetched from the store; the run checks ask GitHub: {prompts.one_line(str(error), 300)}")
    run = runtime.env("GITHUB_RUN_ID")
    text = json.dumps({"schema": 2, "run": int(run) if run.isdigit() else 0, "job": runtime.env("GITHUB_JOB"), "ledgers": parts,
                       **({"runs": runs} if runs else {})}, ensure_ascii=True, separators=(",", ":"))
    if len(text) > MAX_FILE_BYTES:
        raise NotDone(f"the store's ledgers are {len(text)} bytes, over {MAX_FILE_BYTES}")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        out.write(text)
    # For a `ledgers` job (slice 4): the file's hash, which the next job
    # checks before its scripts read it; the tick's step reads its own file.
    runtime.set_output("out_sha256", hashlib.sha256(text.encode("ascii")).hexdigest())
    return "The ledgers from the store: " + "; ".join(said) + "."


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        only = ()
        if len(arguments) == 4 and arguments[2] == "--only":
            only = tuple(name for name in arguments[3].split(",") if name in ledgerstore.LEDGERS)
            if not only:
                raise NotDone("--only names no ledger the store keeps")
            arguments = arguments[:2]
        if len(arguments) != 2 or arguments[0] != "fetch":
            raise NotDone("usage: ledgers_fetch.py fetch <file> [--only <ledger>,...]")
        # A name made for this run, for a `ledgers` job's artifact (no other job can upload under it first).
        runtime.set_output("suffix", secrets.token_hex(8))
        print(fetch(arguments[1], only))
    except BaseException as error:  # noqa: BLE001 - never a failed tick
        if isinstance(error, KeyboardInterrupt):
            raise
        if isinstance(error, runtime.Stop):
            return 0
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        print(f"::warning::the ledgers were not fetched from the store; Plan reads them from GitHub: {prompts.one_line(words, 400)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
