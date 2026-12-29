"""The company hub's widgets read from a live source (ticket 2510, control#4343;
the second, open issues, ticket 3399, control#4699; the third, pull requests
merged in the last seven days, ticket 4682, control#6478).

The hub's first live widget is one business total: the pull requests open
across the business's GitHub organisation, read from GitHub's search API
(`GET /search/issues`, its `total_count`) through this repository's own
GitHub client (agentlib/github.py). The widget carries its source link (the
same search on github.com) and the time it was read.

A read that fails is a source error with a short reason code, never a zero:
an error status from GitHub, its rate limit, GitHub out of reach, an answer
with no whole, non-negative `total_count`, or a search GitHub says it did
not finish (`incomplete_results`, so the total may be short). A real answer
of `total_count: 0` is a healthy zero.

GitHub's contract, read 2026-12-19 (REST API version 2022-11-28, the version
the client sends): https://docs.github.com/en/rest/search/search#search-issues-and-pull-requests
answers 200 with `total_count`, `incomplete_results` and `items`; 304, 403
(also the rate limit), 422 (validation failed, e.g. no `q`) and 503.

The second widget, the issues open across the organisation, is read the
same way (`q=org:<org> is:issue is:open`, `read_issues`), with the same
source link, read time and source errors. Either widget shown with `now`
(`show(widget, now=...)`) is stale once it was read more than `STALE_AFTER`
before it: the hub marks it amber and says when it was read, and still shows
the total it read. Without `now` nothing is stale, as before.

The third widget, the pull requests merged across the organisation in the
last `MERGED_DAYS` days, is read the same way (`read_merged`,
`q=org:<org> is:pr is:merged merged:>=<date>`). The date is the read's own
time less those days, in UTC, so its source link opens the search it counted.

Nothing here schedules a refresh or writes the hub's summary: those are
other tickets (control#2046 and ticket 2361's parts).
"""

from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone

from agentlib import github

__all__ = ["TITLE", "ISSUES_TITLE", "STALE_AFTER", "TONES", "query", "source_link", "issues_query",
           "issues_link", "MERGED_TITLE", "MERGED_DAYS", "merged_query", "merged_link", "read", "read_issues",
           "read_merged", "freshness", "show"]

TITLE = "Open pull requests"
ISSUES_TITLE = "Open issues"
MERGED_DAYS = 7
MERGED_TITLE = f"Merged pull requests ({MERGED_DAYS} days)"
SOURCE = "GitHub"
# The same line the hub's summary draws for a stale source (hubsummary.py).
STALE_AFTER = timedelta(hours=24)
# How the hub colours each state of a widget.
TONES = {"ok": "green", "stale": "amber", "failed": "red"}


def _org(org: str) -> str:
    if not isinstance(org, str) or not org.strip() or any(c.isspace() for c in org.strip()):
        raise ValueError("org: expected one GitHub organisation name")
    return org.strip()


def query(org: str) -> str:
    """The search the total counts: every open pull request in `org`."""
    return f"org:{_org(org)} is:pr is:open"


def source_link(org: str) -> str:
    """Where a person sees the same number on github.com."""
    return "https://github.com/search?" + urllib.parse.urlencode({"q": query(org), "type": "pullrequests"})


def issues_query(org: str) -> str:
    """The second widget's search: every open issue in `org`."""
    return f"org:{_org(org)} is:issue is:open"


def issues_link(org: str) -> str:
    """Where a person sees the open issues' number on github.com."""
    return "https://github.com/search?" + urllib.parse.urlencode({"q": issues_query(org), "type": "issues"})


def merged_query(org: str, now: datetime) -> str:
    """The third widget's search: every pull request in `org` merged on or
    after the UTC day `MERGED_DAYS` days before `now`."""
    since = (_aware(now) - timedelta(days=MERGED_DAYS)).astimezone(timezone.utc).date()
    return f"org:{_org(org)} is:pr is:merged merged:>={since.isoformat()}"


def merged_link(org: str, now: datetime) -> str:
    """Where a person sees the merged pull requests' number on github.com."""
    return "https://github.com/search?" + urllib.parse.urlencode({"q": merged_query(org, now), "type": "pullrequests"})


def _aware(when: datetime) -> datetime:
    if when.tzinfo is None:
        raise ValueError("now: the time has no zone")
    return when


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _failed(widget: dict, error: str) -> dict:
    return {**widget, "state": "failed", "total": None, "error": error}


def read(gh, org: str, now: datetime | None = None) -> dict:
    """The widget, read now: `{title, source, link, read_at, state, total, error}`.
    `state` is `ok` (with `total`, an int) or `failed` (with `error`, a reason
    code, and `total` None). `gh` is an agentlib.github.GitHub client."""
    return _search(gh, TITLE, query(org), source_link(org), now)


def read_issues(gh, org: str, now: datetime | None = None) -> dict:
    """The open issues widget, read now, in the same shape as `read`."""
    return _search(gh, ISSUES_TITLE, issues_query(org), issues_link(org), now)


def read_merged(gh, org: str, now: datetime | None = None) -> dict:
    """The merged pull requests widget, read now, in the same shape as `read`."""
    when = _aware(now or datetime.now(timezone.utc))
    return _search(gh, MERGED_TITLE, merged_query(org, when), merged_link(org, when), when)


def _search(gh, title: str, q: str, link: str, now: datetime | None) -> dict:
    """One total from GitHub's search: the path every live widget here reads."""
    when = now or datetime.now(timezone.utc)
    if when.tzinfo is None:
        raise ValueError("now: the time has no zone")
    widget = {"title": title, "source": SOURCE, "link": link, "read_at": _iso(when),
              "state": "ok", "total": None, "error": None}
    try:
        answer = gh.get("/search/issues", q=q, per_page=1)
    except github.RateLimited:
        return _failed(widget, "github_rate_limited")
    except github.GitHubError as error:
        return _failed(widget, "github_unreachable" if error.status == 0 else f"github_{error.status}")
    except ValueError:
        # The client's json.loads: an answer that is not JSON.
        return _failed(widget, "bad_answer")
    if not isinstance(answer, dict):
        return _failed(widget, "bad_answer")
    total = answer.get("total_count")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return _failed(widget, "bad_answer")
    if answer.get("incomplete_results") is True:
        return _failed(widget, "incomplete")
    return {**widget, "total": total}


def _read_at(widget: dict) -> datetime:
    return datetime.strptime(widget["read_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def freshness(widget: dict, now: datetime | None = None, stale_after: timedelta = STALE_AFTER) -> str:
    """`failed` for a failed read; `stale` for a good one read more than
    `stale_after` before `now`; else `ok`. Its tone is `TONES[...]`. Without
    `now` nothing is stale."""
    if widget["state"] != "ok":
        return "failed"
    if now is None:
        return "ok"
    if now.tzinfo is None:
        raise ValueError("now: the time has no zone")
    return "stale" if now - _read_at(widget) > stale_after else "ok"


def show(widget: dict, now: datetime | None = None, stale_after: timedelta = STALE_AFTER) -> str:
    """The widget as the hub shows it: one line, the total or the source's
    error, then when it was read and the source link. Never a 0 for a
    failed read. With `now`, a reading older than `stale_after` says it is
    stale (amber) and keeps its total."""
    at = f"{_read_at(widget):%Y-%m-%d %H:%M} UTC"
    state = freshness(widget, now, stale_after)
    if state == "stale":
        head = f"{widget['title']}: {widget['total']} · stale ({TONES['stale']}): read {at}"
    elif state == "ok":
        head = f"{widget['title']}: {widget['total']} · read {at}"
    else:
        head = f"{widget['title']}: source error ({widget['source']}: {widget['error']}) · tried {at}"
    return f"{head} · source {widget['link']}"
