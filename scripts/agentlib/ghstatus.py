"""Whether GitHub itself is down: its public status page
(docs/how-it-works.md, "When GitHub itself is down").

On 2026-12-02 GitHub's Actions and its issue lists broke for hours. Runs the
tick started never began, the `working` labels they left went stale, and the
planner cleared them and then marked the tickets stuck for a person, though
nothing was wrong with the work. Review runs that died with GitHub counted as
dead reviews the same way.

`read` asks the status page (githubstatus.com, the public Statuspage API)
once a tick. While Actions, webhooks, pull requests, the API or git
operations are in a partial or major outage, the planner starts nothing,
dispatches no review and marks nothing stale or stuck; the starts resume on
the first tick after GitHub reports them working. Degraded performance alone
pauses nothing. When the page cannot be read, nothing is paused (the tick
runs as before).

`incidents` reads the same page's incident history (its last 50 incidents),
for the shift doctor's weekly count of what GitHub cost us (agentlib/
ghcost.py, the related change): each incident trimmed to its name, impact, times and
the parts of GitHub it named. Standard library only.
"""

from __future__ import annotations

import json
import urllib.request

__all__ = ["read", "outage_of", "URL", "WATCHED", "incidents", "trim_incidents", "INCIDENTS_URL"]

URL = "https://www.githubstatus.com/api/v2/summary.json"
INCIDENTS_URL = "https://www.githubstatus.com/api/v2/incidents.json"
TIMEOUT_SECONDS = 6
MAX_BYTES = 512 * 1024
# The parts of GitHub a run needs, by the status page's own names.
WATCHED = ("Actions", "Webhooks", "Pull Requests", "API Requests", "Git Operations")
DOWN = {"partial_outage": "a partial outage", "major_outage": "a major outage"}


def outage_of(summary) -> str:
    """The reason to pause, in words, from the status page's summary, or ''."""
    if not isinstance(summary, dict) or not isinstance(summary.get("components"), list):
        return ""
    down = [(c.get("name"), c.get("status")) for c in summary["components"]
            if isinstance(c, dict) and c.get("name") in WATCHED and c.get("status") in DOWN]
    if not down:
        return ""
    worst = "major_outage" if any(status == "major_outage" for _, status in down) else "partial_outage"
    names = ", ".join(sorted({name for name, _ in down}))
    return f"GitHub reports {DOWN[worst]} of {names} (githubstatus.com)"


def _get(url: str, fetch=None) -> bytes:
    if fetch is not None:
        return fetch(url)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "agents-tick"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - a fixed https address
        return response.read(MAX_BYTES + 1)


def _short(value, most: int) -> str:
    return " ".join(str(value or "").split())[:most]


def trim_incidents(data) -> list:
    """The incident history (`incidents.json`) as the doctor keeps it: per
    incident {id, name, impact, started_at, resolved_at, components, link},
    without its updates' words. Anything out of shape is left out."""
    out = []
    listed = data.get("incidents") if isinstance(data, dict) else None
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict) or not (item.get("started_at") or item.get("created_at")):
            continue
        names = sorted({_short(c.get("name"), 60) for c in item.get("components") or [] if isinstance(c, dict) and c.get("name")})
        out.append({"id": _short(item.get("id"), 40), "name": _short(item.get("name"), 160), "impact": _short(item.get("impact"), 20),
                    "started_at": _short(item.get("started_at") or item.get("created_at"), 40), "resolved_at": _short(item.get("resolved_at"), 40),
                    "components": names, "link": _short(item.get("shortlink"), 100)})
    return out


def incidents(fetch=None) -> tuple[list | None, str]:
    """(the status page's recent incidents, trimmed; '') or (None, why it
    could not be read). `fetch(url) -> bytes` for the tests."""
    try:
        raw = _get(INCIDENTS_URL, fetch)
        if len(raw) > MAX_BYTES:
            return None, "githubstatus.com's incident history was larger than expected"
        data = json.loads(raw)
    except Exception as error:  # noqa: BLE001 - an unreadable page is a line in the report, never a crash
        return None, f"githubstatus.com's incident history could not be read ({type(error).__name__})"
    if not isinstance(data, dict) or not isinstance(data.get("incidents"), list):
        return None, "githubstatus.com's incident history was not the expected shape"
    return trim_incidents(data), ""


def read(fetch=None) -> str:
    """The reason to pause now, or '' (no outage, or the page could not be
    read). `fetch(url) -> bytes` for the tests."""
    try:
        raw = _get(URL, fetch)
        if len(raw) > MAX_BYTES:
            return ""
        return outage_of(json.loads(raw))
    except Exception:  # noqa: BLE001 - an unreadable page pauses nothing
        return ""
