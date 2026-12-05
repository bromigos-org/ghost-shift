"""What every workflow step needs: the kill switch, input validation, step
outputs and the job summary. Values reach the scripts only through
environment variables; nothing is ever interpolated into a shell script."""

from __future__ import annotations

import atexit
import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone

from .config import Config, NAME_RE
from . import github as github_mod
from .github import ACTIONS_BOT, GitHub

__all__ = [
    "Stop", "env", "fail", "notice", "one_line", "set_output", "summary", "require_enabled", "require_control_repo",
    "require_actor", "need_repo", "need_int", "need_sha", "need_choice", "github_from_env", "state_issue", "titled_issue",
]

_SHA = re.compile(r"^[0-9a-f]{40}$")
_INT = re.compile(r"^[0-9]{1,9}$")


class Stop(SystemExit):
    """Ends the step with an error annotation."""


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def fail(message: str):
    print(f"::error::{one_line(message)}")
    raise Stop(1)


def notice(message: str):
    print(f"::notice::{one_line(message)}")


def one_line(text: str) -> str:
    return " ".join(str(text).split())[:1000]


def set_output(name: str, value) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    value = "" if value is None else str(value)
    if not path:
        print(f"[output] {name}={value[:200]}")
        return
    with open(path, "a", encoding="utf-8") as handle:
        if "\n" in value or "\r" in value:
            # A random delimiter, so no value can end its own block.
            delimiter = f"OUT_{secrets.token_hex(16)}"
            handle.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")
        else:
            handle.write(f"{name}={value}\n")


def summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        print(text)
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(text.rstrip("\n") + "\n")


def require_enabled() -> None:
    """The kill switch: anything but exactly `true` stops everything."""
    if env("AGENTS_ENABLED") != "true":
        fail("AGENTS_ENABLED is not `true`: the agents are switched off. Doing nothing.")


def require_control_repo(cfg: Config) -> None:
    """business.yml must describe the repository this is running in."""
    here = env("GITHUB_REPOSITORY")
    expected = f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        fail(f"business.yml describes {expected} but this is {here or 'an unknown repository'}. Fix `org` and `control_repo`.")


def require_actor(cfg: Config) -> None:
    """Who may start a run by hand. Scheduled runs have no human actor; runs
    the tick dispatches are started by github-actions[bot]."""
    if env("GITHUB_EVENT_NAME") == "schedule":
        return
    allowed = set(cfg.allowed_actors) | {ACTIONS_BOT}
    for variable in ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
        who = env(variable)
        if who not in allowed:
            fail(f"{who or 'an unknown account'} may not start this workflow (allowed_actors in business.yml).")


def need_repo(value: str, what: str = "repo") -> str:
    if not NAME_RE.match(value or "") or value in (".", ".."):
        fail(f"input `{what}` is not a repository name")
    return value


def need_int(value: str, what: str, low: int = 1, high: int = 999999999) -> int:
    if not _INT.match(value or "") or not low <= int(value) <= high:
        fail(f"input `{what}` must be a number from {low} to {high}")
    return int(value)


def need_sha(value: str, what: str = "sha") -> str:
    if not _SHA.match(value or ""):
        fail(f"input `{what}` must be a full 40-character commit SHA")
    return value


def need_choice(value: str, what: str, choices) -> str:
    if value not in choices:
        fail(f"input `{what}` must be one of: {', '.join(c or '(empty)' for c in choices)}")
    return value


def github_from_env(variable: str, limit_wait: float | None = None) -> GitHub:
    """A client for the token in `variable`. `limit_wait`: the most it waits
    for GitHub's rate limit, in seconds (agentlib/github.py; without it, the
    process's `GitHub.default_limit_wait`)."""
    token = os.environ.get(variable, "")
    if not token:
        fail(f"{variable} is empty: the step did not get its token")
    return GitHub(token, api=env("GITHUB_API_URL", "https://api.github.com"), limit_wait=limit_wait)


def now() -> datetime:
    """The clock. One place, so tests can set it."""
    return datetime.now(timezone.utc)


def ledger_title(base: str, when: datetime) -> str:
    """Ledger shards share the exact month title (`Runs 2026-11`)."""
    return f"{base} {when.astimezone(timezone.utc).strftime('%Y-%m')}"


def ledger_months(when: datetime, count: int = 2) -> list[datetime]:
    """This month and the one before: what a reader looks at. (`count`
    months back from this one, this one included, for a ledger that is read
    further back: the Lead ledger.)"""
    months = [when.astimezone(timezone.utc)]
    while len(months) < max(1, count):
        months.append(months[-1].replace(day=1) - timedelta(days=1))
    return months


# At most this many issues a read takes by number when GitHub's REST list
# left them out (`labelled_issues`).
MAX_LAGGING_READS = 20


def _note_lagged(gh, repo: str, numbers) -> None:
    """Remember on the client the issues GitHub's REST list hid that the
    GraphQL fallback found (`lagged_found`: {(repo, number)}): the tick's
    Plan cost line counts them (agentlib/plancost.py `lagged`), for the
    doctor's weekly count of what GitHub costs us (agentlib/ghcost.py)."""
    try:
        found = getattr(gh, "lagged_found", None)
        if not isinstance(found, set):
            found = set()
            gh.lagged_found = found
        found.update((str(repo), int(number)) for number in numbers)
    except (AttributeError, TypeError, ValueError):
        pass


def labelled_issues(gh: GitHub, owner: str, repo: str, labels: str | None = None, state: str = "all", since: str | None = None) -> list[dict]:
    """GitHub's REST issue list (`gh.issues`), and every issue its GraphQL
    list has with the label that the REST list left out, read by its number.
    On 2026-12-02 the REST list hid issues for hours: a job's
    digest for the day (so the job ran again, four times), a company's
    digest with an act request, the sandbox's ledgers. `since` keeps what
    GraphQL adds to issues created since then (the REST list's own `since`
    is the update time, which is never earlier). Without GraphQL, or when
    it fails, the REST list alone, as before. One label only: a list of
    several goes to the REST list alone."""
    listed = gh.issues(owner, repo, labels=labels, state=state, **({"since": since} if since else {}))
    if labels and "," in labels:
        return listed
    seen = {issue.get("number") for issue in listed}
    try:
        found = gh.labelled_issue_numbers_graphql(owner, repo, labels or None, state)
    except Exception:  # noqa: BLE001 - no fallback: the REST list alone, as before
        return listed
    missing = [item[0] for item in found if item[0] not in seen and (since is None or str(item[1]) >= since)]
    extra = []
    for number in sorted(missing, reverse=True)[:MAX_LAGGING_READS]:
        try:
            issue = gh.issue(owner, repo, number)
        except Exception:  # noqa: BLE001 - one issue that cannot be read never stops the read
            continue
        if isinstance(issue, dict) and "pull_request" not in issue:
            extra.append(issue)
    _note_lagged(gh, repo, [issue.get("number") for issue in extra if isinstance(issue.get("number"), int)])
    # The ones the REST list missed are the newest: first, as the REST list
    # orders its own (newest first), so a caller that takes the first few
    # takes them too.
    return extra + listed


def state_issues(gh: GitHub, cfg: Config, titles=None, *, strict: bool = False) -> list[dict]:
    """The control repository's state issues (the state label, opened by a
    workflow), oldest first. The REST list first; when it lacks one of
    `titles`, or an issue this run made or found (remembered on the client),
    GitHub's GraphQL list too, once a run: the REST list can lag behind an
    issue just made by half an hour (2026-12-02, the sandbox made its Runs,
    Plan cost and Waits issues again every tick). Strict readers repeat required
    discovery and propagate failure instead of authorizing from a partial list."""
    listed = {int(i["number"]): i for i in gh.issues(cfg.org, cfg.control_repo, labels=cfg.label("state"), state="all")}
    found = {n: i for n, i in listed.items() if (i.get("user") or {}).get("login") == ACTIONS_BOT}
    known = getattr(gh, "_state_issues", None)
    if known is None:
        known = {}
        try:
            gh._state_issues = known
        except AttributeError:
            pass
    missing = set(known) - set(found) or (set(titles or ()) - {i.get("title") for i in found.values()})
    # A full older shard can satisfy the title while REST hides its successor.
    from .ledgerwrite import WRITE_LIMIT
    rotating = any(int(i.get("comments") or 0) >= WRITE_LIMIT for i in found.values())
    if (missing or rotating) and (strict or not getattr(gh, "_state_issues_read", False)):
        try:
            discovered = gh.labelled_issues_graphql(cfg.org, cfg.control_repo, cfg.label("state"), **({"strict": True} if strict else {}))
            for issue in discovered:
                if issue["user"]["login"] == ACTIONS_BOT:
                    known[int(issue["number"])] = issue
                    if int(issue["number"]) not in listed:
                        _note_lagged(gh, cfg.control_repo, [int(issue["number"])])
        except Exception as error:  # noqa: BLE001 - optional discovery retains the REST fallback
            if strict:
                if isinstance(error, github_mod.GitHubError):
                    raise
                raise github_mod.GitHubError(0, "POST", "graphql", "strict state discovery unavailable") from error
        try:
            gh._state_issues_read = True
        except AttributeError:
            pass
    for number, issue in known.items():
        # What the REST list says of an issue it does list wins: only an
        # issue it does not list yet is taken from what this run remembers.
        if number not in listed:
            found[number] = issue
    return [found[n] for n in sorted(found)]


def _remember(gh: GitHub, issue: dict) -> None:
    try:
        known = getattr(gh, "_state_issues", None)
        if known is None:
            known = gh._state_issues = {}
        known[int(issue["number"])] = issue
    except (AttributeError, KeyError, TypeError, ValueError):
        pass


def titled_issue(gh: GitHub, cfg: Config, title: str, body: str, create: bool = True) -> dict | None:
    """The issue in the control repo with exactly this title and the state
    label, made on first use. Open or closed: closing it changes nothing.

    Only an issue opened by a workflow counts, so nobody can swap in their own.
    Found through `state_issues` (the REST list, and GraphQL when the list
    has not caught up), so a lagging list never makes it twice. When there
    are several (made while the list lagged), the oldest is the one; each
    newer one that is still open is closed with a pointer to it. Readers
    (`ledger_comments`) read the lines of all of them.
    """
    same = [issue for issue in state_issues(gh, cfg, titles=(title,)) if issue.get("title") == title]
    if same:
        keep = same[0]
        for extra in same[1:]:
            if extra.get("state") == "open":
                try:
                    gh.comment(cfg.org, cfg.control_repo, int(extra["number"]), f"A duplicate of #{int(keep['number'])}, made while GitHub's issue list "
                               "lagged. Its lines are still read with that one's; nothing new is written here.")
                    gh.close_issue(cfg.org, cfg.control_repo, int(extra["number"]), reason="not_planned")
                    extra["state"] = "closed"
                except Exception:  # noqa: BLE001 - closing a duplicate is tidying, never a failure
                    pass
        return keep
    if not create:
        return None
    made = gh.create_issue(cfg.org, cfg.control_repo, title, body, [cfg.label("state")])
    _remember(gh, dict(made, title=made.get("title") or title, state=made.get("state") or "open", user=made.get("user") or {"login": ACTIONS_BOT}))
    return made


def state_issue(gh: GitHub, cfg: Config, base: str, body: str, create: bool = True, when: datetime | None = None) -> dict | None:
    """A monthly ledger shard with comment headroom; all shards stay readable."""
    from . import ledgerwrite
    return ledgerwrite.issue(gh, cfg, ledger_title(base, when or now()), body, create)


# The ledgers' lines from the session store for this process (the related change,
# slice 4): a script that reads ledgers in a job holding a GitHub token (the
# start check, the doctor, the retro) takes them from the file its run's own
# `ledgers` job fetched (agentlib/ledgerread.py `use_file`), store-first with
# GitHub's tail and GitHub's whole read as the fallback. None: every read is
# GitHub's, as before.
STORE_LEDGERS: dict | None = None


def ledger_comments(gh: GitHub, cfg: Config, base: str, when: datetime | None = None, months: int = 2, since: datetime | None = None,
                    direct: bool = False, *, strict: bool = False) -> list[dict]:
    """Every comment of this month's and last month's ledger issue (or of
    the last `months` months'); with `since`, only those written or edited
    since then. Store-first when this process has the store's lines
    (STORE_LEDGERS), unless `direct` or `strict`. Strict reads require successful
    discovery whenever the REST listing needs its GraphQL fallback."""
    if STORE_LEDGERS is not None and not direct and not strict:
        from . import ledgerread  # here: ledgerread imports this module
        return ledgerread.comments(gh, cfg, base, when or now(), STORE_LEDGERS, months=months, since=since)[0]
    when = when or now()
    titles = {ledger_title(base, month) for month in ledger_months(when, months)}
    out: list[dict] = []
    for issue in state_issues(gh, cfg, titles=(ledger_title(base, when),), strict=strict):
        if issue.get("title") in titles:
            if since is None:
                out += gh.comments(cfg.org, cfg.control_repo, issue["number"])
            else:
                out += gh.comments(cfg.org, cfg.control_repo, issue["number"], since=since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    return out


def run_id() -> int:
    value = env("GITHUB_RUN_ID")
    return int(value) if value.isdigit() else 0


def github_calls_lines(clients=None) -> list[str]:
    """What this process's GitHub clients spent, one line per budget (the
    limit their answers named: the App installation's, or a workflow's own
    token's): the requests that counted against it, the ones GitHub answered
    304 (free), what is left and when it resets, and the reads that took the
    most. [] when nothing was sent. On 2 and 3 Dec 2026 the App's budget ran
    low with only the tick's Plan step measured; this says every job's share."""
    groups: dict = {}
    for client in (list(github_mod.CLIENTS) + list(github_mod.SPENT)) if clients is None else list(clients):
        sent = getattr(client, "calls", 0) or 0
        if not sent:
            continue
        core = (getattr(client, "rate", None) or {}).get("core") or {}
        key = core.get("limit") or 0
        group = groups.setdefault(key, {"sent": 0, "free": 0, "left": None, "reset": None, "endpoints": {}})
        group["sent"] += sent
        group["free"] += getattr(client, "not_modified", 0) or 0
        if core.get("remaining") is not None and (group["left"] is None or core["remaining"] < group["left"]):
            group["left"], group["reset"] = core["remaining"], core.get("reset")
        for name, count in (getattr(client, "endpoint_calls", None) or {}).items():
            group["endpoints"][name] = group["endpoints"].get(name, 0) + count
    where = "/".join(part for part in (env("GITHUB_WORKFLOW"), env("GITHUB_JOB")) if part) or "this process"
    lines = []
    for limit, group in sorted(groups.items(), key=lambda kv: -kv[1]["sent"]):
        top = ", ".join(f"{name} {count}" for name, count in sorted(group["endpoints"].items(), key=lambda kv: -kv[1])[:5])
        budget = f"a budget of {limit}/h" if limit else "an unnamed budget"
        left = (f"; {group['left']} left, reset {datetime.fromtimestamp(group['reset'], timezone.utc).strftime('%H:%M')} UTC"
                if group["left"] is not None and group["reset"] else "")
        lines.append(f"GitHub calls ({where}, {budget}): {group['sent'] - group['free']} counted, {group['free']} answered 304 (free){left}. Most: {top}.")
    return lines


def report_github_calls() -> None:
    """At the end of a step inside GitHub Actions: print `github_calls_lines`.
    Never fails the step."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        for line in github_calls_lines():
            print(line, flush=True)
    except Exception:  # noqa: BLE001 - a measurement never fails the job
        pass


atexit.register(report_github_calls)
