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
from . import brokerclient, github as github_mod
from .github import ACTIONS_BOT, GitHub, api as github_api

__all__ = [
    "Stop", "env", "fail", "notice", "one_line", "set_output", "summary", "require_enabled", "require_control_repo",
    "require_actor", "events_app_dispatch", "need_repo", "need_int", "need_sha", "need_choice", "github_from_env", "state_issue", "titled_issue",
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


FORGE_ENGINE = "forge-engine"        # the engine's account on the lab's forge (home_files.py lets a file's jobs start for it alone)


def require_actor(cfg: Config) -> None:
    """Who may start a run by hand. Scheduled runs have no human actor; runs
    the tick dispatches are started by github-actions[bot].

    On the lab's forge (AGENT_RUN_PLACE) its own account starts them, and
    nobody else: a login there says nothing of who has it on GitHub. It
    gives a job no GITHUB_TRIGGERING_ACTOR, which is checked when it is
    there. A step of a chain has more than this name: the broker started
    its run and gives its words once."""
    if env("GITHUB_EVENT_NAME") == "schedule":
        return
    forge = env("AGENT_RUN_PLACE") == "forge"
    allowed = {FORGE_ENGINE, ACTIONS_BOT} if forge else set(cfg.allowed_actors) | {ACTIONS_BOT}
    for variable in ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
        who = env(variable)
        if forge and not who and variable == "GITHUB_TRIGGERING_ACTOR":
            continue
        if who not in allowed:
            fail(f"{who or 'an unknown account'} may not start this workflow (allowed_actors in business.yml).")


def events_app_dispatch(cfg: Config) -> bool:
    """A run the account broker dispatched with the business's events App
    (business.yml `events.app`): the tick keeper's restart of the heartbeat
    chain (docs/events.md, "The tick keeper"), and VECTOR's desk started from
    the app or by the calendar (docs/desk.md). True only when both the actor
    and the triggering actor are exactly that login; never another App, never
    a person. Which workflows take such a run is the caller's to decide."""
    app = getattr(cfg, "events_app", "")
    return bool(app) and env("GITHUB_ACTOR") == app and env("GITHUB_TRIGGERING_ACTOR") == app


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


GITHUB_TOKEN_RE = re.compile(r"(?:gh[a-z]|github_pat)_[A-Za-z0-9]")


class OnTheForge(github_mod.NoGitHub):
    """The client of a job on the lab forge that has no token of GitHub's. The store's kept run (docs/sessions.md, "Runs kept once") is the word
    on it, settled or not, as agentlib/homes.py `_run_there` has it for the tick: a run re-run since reads as its last kept attempt, which can
    only keep a line from counting. One the store hasn't is an error, never "no such run": the step stops and is begun again, and the record
    may be there by then."""

    def workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        kept = github_mod.KEPT_RUNS.get((str(repo).lower(), int(run_id)))
        return dict(kept) if kept is not None else super().workflow_run(owner, repo, run_id)

    def refresh_workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        kept = github_mod.KEPT_RUNS.get((str(repo).lower(), int(run_id)))
        return dict(kept) if kept is not None else super().refresh_workflow_run(owner, repo, run_id)


def github_from_env(variable: str, limit_wait: float | None = None, leftovers: bool = False) -> GitHub:
    """A client for the token in `variable`. `limit_wait`: the most it waits
    for GitHub's rate limit, in seconds (agentlib/github.py; without it, the
    process's `GitHub.default_limit_wait`). `leftovers`: it may read what a
    repository that moved left at GitHub, which every other client refuses
    unsent (agentlib/moved.py).

    On the lab forge a job may have no token of GitHub's, and needs none for
    a repository that lives there: it gets a client that refuses every call,
    unsent. There `github.token` is the forge's own, which must never be sent
    to GitHub, so only a token in GitHub's form counts."""
    token = os.environ.get(variable, "")
    if brokerclient.on_forge() and not GITHUB_TOKEN_RE.match(token):
        return OnTheForge(f"this run is on the lab forge and has no GitHub token in {variable}")
    if not token:
        fail(f"{variable} is empty: the step did not get its token")
    return GitHub(token, api=github_api(), limit_wait=limit_wait, leftovers=leftovers)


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
    # One list a Plan (`state_list` is a once-read there; 2026-12-13: 66 of a
    # Plan's 600 calls were this list read again by each ledger and check).
    # A client without it (a test's fake) lists as before.
    lister = getattr(gh, "state_list", None)
    every = lister(cfg.org, cfg.control_repo, cfg.label("state")) if callable(lister) else gh.issues(cfg.org, cfg.control_repo, labels=cfg.label("state"), state="all")
    listed = {int(i["number"]): i for i in every}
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
    _note_titles(gh, cfg.control_repo, found.values())
    return [found[n] for n in sorted(found)]


def _note_titles(gh: GitHub, repo: str, issues) -> None:
    """The state issues' titles on the client, by (repository, number), so
    that a comment on a ledger's issue is noted for the session store
    (agentlib/ledgerdirect.py, `GitHub.comment`)."""
    try:
        titles = getattr(gh, "_ledger_titles", None)
        if titles is None:
            titles = gh._ledger_titles = {}
        for issue in issues:
            titles[(repo, int(issue["number"]))] = str(issue.get("title") or "")
    except (AttributeError, KeyError, TypeError, ValueError):
        pass


def _remember(gh: GitHub, issue: dict, repo: str | None = None) -> None:
    try:
        known = getattr(gh, "_state_issues", None)
        if known is None:
            known = gh._state_issues = {}
        known[int(issue["number"])] = issue
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    if repo:
        _note_titles(gh, repo, [issue])


def not_lost(gh, cfg: Config, title: str) -> None:
    """Before a state issue is made because none was found, on the lab forge: is there one of the engine's own that lost its label?
    Then nothing is made over it in silence. The caller fails and says which. Nothing at GitHub."""
    from . import homes
    if not brokerclient.on_forge() or not homes.on_forge(gh, cfg.control_repo):
        return
    number = gh.lost_record(cfg.org, cfg.control_repo, title)
    if number is not None:
        raise github_mod.GitHubError(0, "GET", f"repos/{cfg.org}/{cfg.control_repo}/issues/{number}",
                                     f"#{number} \"{title}\" is the engine's own, but its label {cfg.label('state')} is gone or was given by someone else. "
                                     "Nothing is written until the engine's account gives it that label again, or the issue is renamed so that a new one is made")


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
    not_lost(gh, cfg, title)
    made = gh.create_issue(cfg.org, cfg.control_repo, title, body, [cfg.label("state")])
    _remember(gh, dict(made, title=made.get("title") or title, state=made.get("state") or "open", user=made.get("user") or {"login": ACTIONS_BOT}),
              cfg.control_repo)
    return made


def state_issue(gh: GitHub, cfg: Config, base: str, body: str, create: bool = True, when: datetime | None = None) -> dict | None:
    """A monthly ledger shard with comment headroom; all shards stay readable."""
    from . import ledgerwrite
    return ledgerwrite.issue(gh, cfg, ledger_title(base, when or now()), body, create)


# The ledgers' lines from the session store for this process (ticket 732,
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
    (STORE_LEDGERS), or the client has them (Plan's, `store_parts`: agentlib/scopeplan.py),
    unless `direct` or `strict`. Strict reads require successful
    discovery whenever the REST listing needs its GraphQL fallback."""
    held = STORE_LEDGERS if STORE_LEDGERS is not None else getattr(gh, "__dict__", {}).get("store_parts")
    if held is not None and not direct and not strict:
        from . import ledgerread  # here: ledgerread imports this module
        return ledgerread.comments(gh, cfg, base, when or now(), held, months=months, since=since)[0]
    when = when or now()
    if not direct:
        # (A direct read is asked for by one that knows: ledgerread.comments' own fallback, session_tick's.)
        from . import ledgerread, ledgerstore
        ledgerread.only_github(cfg, ledgerstore.BY_TITLE.get(base), None, when, months, since)
    if STORE_LEDGERS is not None and since is None:
        # A process with the store's ledgers that still reads one whole from GitHub says so, once a read
        # (2026-12-21: the scope anchor's strict Reviews read was 184 of a publish's 213 calls, and nothing said
        # which). Reached only by a direct or strict read here; ledgerread.comments says its own fallbacks.
        print(f"::notice::the {base} ledger is read whole from GitHub here ({'strict' if strict else 'direct'})")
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
        group = groups.setdefault(key, {"sent": 0, "free": 0, "left": None, "reset": None, "endpoints": {}, "repos": {}})
        group["sent"] += sent
        group["free"] += getattr(client, "not_modified", 0) or 0
        if core.get("remaining") is not None and (group["left"] is None or core["remaining"] < group["left"]):
            group["left"], group["reset"] = core["remaining"], core.get("reset")
        for name, count in (getattr(client, "endpoint_calls", None) or {}).items():
            group["endpoints"][name] = group["endpoints"].get(name, 0) + count
        for name, count in (getattr(client, "repo_calls", None) or {}).items():
            group["repos"][name] = group["repos"].get(name, 0) + count
    where = "/".join(part for part in (env("GITHUB_WORKFLOW"), env("GITHUB_JOB")) if part) or "this process"
    lines = []
    for limit, group in sorted(groups.items(), key=lambda kv: -kv[1]["sent"]):
        top = ", ".join(f"{name} {count}" for name, count in sorted(group["endpoints"].items(), key=lambda kv: -kv[1])[:5])
        budget = f"a budget of {limit}/h" if limit else "an unnamed budget"
        left = (f"; {group['left']} left, reset {datetime.fromtimestamp(group['reset'], timezone.utc).strftime('%H:%M')} UTC"
                if group["left"] is not None and group["reset"] else "")
        lines.append(f"GitHub calls ({where}, {budget}): {group['sent'] - group['free']} counted, {group['free']} answered 304 (free){left}. Most: {top}.")
        # What each repository costs: which one moving home takes how many calls off GitHub (2026-12-22).
        repos = ", ".join(f"{name} {count}" for name, count in sorted(group["repos"].items(), key=lambda kv: (-kv[1], kv[0])) if count > 0)
        if repos:
            lines.append(f"  Counted by repository: {repos}.")
    return lines


def report_github_calls() -> None:
    """At the end of a step inside GitHub Actions: print `github_calls_lines`,
    and add what this process spent to its job's file, which the job's last
    step hands on (agentlib/ghspend.py; docs/shift-doctor.md, "GitHub spend
    by consumer"). Never fails the step."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        for line in github_calls_lines():
            print(line, flush=True)
    except Exception:  # noqa: BLE001 - a measurement never fails the job
        pass
    try:
        from . import ghspend
        ghspend.note(ghspend.budgets_of(list(github_mod.CLIENTS) + list(github_mod.SPENT)))
    except Exception:  # noqa: BLE001 - a measurement never fails the job
        pass


atexit.register(report_github_calls)
