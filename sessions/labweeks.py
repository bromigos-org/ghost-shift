"""The lab's weekly readings for How we're improving (docs/sessions.md, "How
we're improving", "From the lab"): how long CI jobs waited for a runner and
what the lab's merge line merged, week by week, read from the lab's
Prometheus.

The store's configuration names it: `"lab_weeks": {"url": "http://<prometheus>:9090",
"orgs": {"<github org>": "<company slug>"}, "line_company": "<slug>"}`. Each
GitHub organization's CI jobs are that company's (ARC's
`gha_job_startup_duration_seconds`, by `organization`); the merge line's
merges (`merge_queue_merged_total`, by `repo`) are `line_company`'s. Without
it, those numbers say they are not read, never a zero.

Each week is read as an instant query at the week's end over the seven days
before it (`[7d]`; a week across a clock change is an hour off). Prometheus
keeps its own history (30 days in the lab): a week older than that has no
reading and is null. Kept LAB_CACHE_SECONDS whoever asks, so one store asks
the lab at most that often.

Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

__all__ = ["Reader", "check_config", "queries", "LAB_CACHE_SECONDS"]

LAB_CACHE_SECONDS = 3600
TIMEOUT_SECONDS = 5
MAX_BYTES = 512 * 1024
_URL_RE = re.compile(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_ORG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}")

# Each query by name: what it reads, by which label ("" for one number of
# every configured organization together).
STARTUP = "gha_job_startup_duration_seconds"


def queries(orgs: list, seconds: int, companies: dict | None = None) -> dict:
    """The queries for a window of `seconds` before the instant they are
    asked at (a week across a clock change is not 7 x 24 hours). Each
    company's quantiles are over all its organizations' jobs together
    (`companies`: {slug: [organizations]}), never averaged."""
    match = "|".join(sorted(orgs))
    pick, span = f'{{organization=~"{match}"}}', f"[{int(seconds)}s]"
    each = {}
    for slug, mine in sorted((companies or {}).items()):
        own = f'{{organization=~"{"|".join(sorted(mine))}"}}'
        each[f"ci_wait_p50_s@{slug}"] = (f"histogram_quantile(0.5, sum by (le) (increase({STARTUP}_bucket{own}{span})))", "")
        each[f"ci_wait_p90_s@{slug}"] = (f"histogram_quantile(0.9, sum by (le) (increase({STARTUP}_bucket{own}{span})))", "")
    return {
        **each,
        "ci_wait_p50_s_all": (f"histogram_quantile(0.5, sum by (le) (increase({STARTUP}_bucket{pick}{span})))", ""),
        "ci_wait_p90_s_all": (f"histogram_quantile(0.9, sum by (le) (increase({STARTUP}_bucket{pick}{span})))", ""),
        "ci_waited_s": (f"sum by (organization) (increase({STARTUP}_sum{pick}{span}))", "organization"),
        "ci_jobs": (f"sum by (organization) (increase({STARTUP}_count{pick}{span}))", "organization"),
        "line_merged": (f"sum by (repo) (increase(merge_queue_merged_total{span}))", "repo"),
    }


def check_config(raw) -> dict:
    if (not isinstance(raw, dict) or set(raw) - {"url", "orgs", "line_company"} or not isinstance(raw.get("url"), str)
            or not _URL_RE.fullmatch(raw["url"]) or not isinstance(raw.get("orgs"), dict) or len(raw["orgs"]) > 20
            or not all(isinstance(k, str) and _ORG_RE.fullmatch(k) and isinstance(v, str) and _NAME_RE.fullmatch(v) for k, v in raw["orgs"].items())
            or not (raw.get("line_company") is None or (isinstance(raw["line_company"], str) and _NAME_RE.fullmatch(raw["line_company"])))):
        raise ValueError("`lab_weeks` has `url` (the lab's Prometheus, http://host:port), `orgs` ({GitHub organization: company}) "
                         "and, if the lab's merge line is a company's, `line_company`")
    return {"url": raw["url"], "orgs": dict(raw["orgs"]), "line_company": raw.get("line_company")}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) and number >= 0 else None


class Reader:
    """The lab's readings for given week ends, kept LAB_CACHE_SECONDS."""

    def __init__(self, url: str, orgs: dict, line_company: str | None = None, fetch=None):
        self.url, self.orgs, self.line_company = url.rstrip("/"), orgs, line_company
        self.fetch = fetch or self._fetch
        self.lock = threading.Lock()
        self.kept: dict = {}

    def _fetch(self, query: str, at: datetime) -> list:
        target = f"{self.url}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": f"{at.timestamp():.0f}"})
        with urllib.request.urlopen(urllib.request.Request(target, headers={"Accept": "application/json"}), timeout=TIMEOUT_SECONDS) as answer:
            body = answer.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("the answer is larger than the store keeps")
        data = json.loads(body)
        if not isinstance(data, dict) or data.get("status") != "success":
            raise ValueError("Prometheus did not answer success")
        return [r for r in (data.get("data") or {}).get("result") or [] if isinstance(r, dict)]

    def week(self, start: datetime, end: datetime, now: datetime) -> dict | None:
        """{name: {label value: number}} for [start, end), None when the lab
        could not be read. A finished window's reading never changes, so it
        is kept; a failed one is asked again after LAB_CACHE_SECONDS."""
        key = (start.isoformat(), end.isoformat())
        with self.lock:
            found = self.kept.get(key)
            if found and (found[0] is not None or (now - found[1]).total_seconds() < LAB_CACHE_SECONDS):
                return found[0]
        out: dict | None = {}
        try:
            for name, (query, label) in queries(list(self.orgs), (end - start).total_seconds(), self.companies()).items():
                values = {}
                for row in self.fetch(query, end):
                    who = (row.get("metric") or {}).get(label) if label else ""
                    value = _number((row.get("value") or [None, None])[1])
                    if isinstance(who, str) and (who == "" or _REPO_RE.fullmatch(who)) and value is not None:
                        values[who] = value
                out[name] = values
        except (OSError, urllib.error.URLError, ValueError, TimeoutError, KeyError, IndexError, TypeError):
            out = None
        with self.lock:
            self.kept[key] = (out, now)
            if len(self.kept) > 128:
                self.kept.pop(next(iter(self.kept)))
        return out

    def companies(self) -> dict:
        out: dict = {}
        for org, slug in self.orgs.items():
            out.setdefault(slug, []).append(org)
        return out

    @staticmethod
    def _ci(found: dict, orgs: list, p50, p90) -> dict:
        """CI numbers for these organizations: null where no series was read
        (no history, or no job), never a zero standing for nothing."""
        counted = [found["ci_jobs"][org] for org in orgs if org in found["ci_jobs"]]
        jobs = sum(counted) if counted else None
        waited = [found["ci_waited_s"][org] for org in orgs if org in found["ci_waited_s"]]
        ran = jobs is not None and jobs >= 1
        return {"ci_jobs": round(jobs) if jobs is not None else None,
                "ci_wait_p50_s": round(p50) if ran and p50 is not None else None,
                "ci_wait_p90_s": round(p90) if ran and p90 is not None else None,
                "ci_waited_h": round(sum(waited) / 3600, 1) if ran and waited else None}

    def _lines(self, found: dict) -> dict | None:
        return {repo: round(n) for repo, n in sorted(found["line_merged"].items())} or None

    def company_week(self, slug: str, start: datetime, end: datetime, now: datetime) -> dict | None:
        """One company's window: its CI jobs' waits (one organization's
        quantiles; never several added up) and, if the merge line is its,
        what each repository merged and their sum. None: the lab could not
        be read."""
        found = self.week(start, end, now)
        if found is None:
            return None
        orgs = [org for org, company in self.orgs.items() if company == slug]
        out = self._ci(found, orgs, (found.get(f"ci_wait_p50_s@{slug}") or {}).get(""), (found.get(f"ci_wait_p90_s@{slug}") or {}).get(""))
        lines = self._lines(found) if self.line_company == slug else None
        out.update(lines=lines, line_merged=sum(lines.values()) if lines else None)
        return out

    def all_week(self, start: datetime, end: datetime, now: datetime) -> dict | None:
        """Every configured organization's CI together (the caller makes sure
        it may see them all)."""
        found = self.week(start, end, now)
        if found is None:
            return None
        return self._ci(found, list(self.orgs), found["ci_wait_p50_s_all"].get(""), found["ci_wait_p90_s_all"].get(""))
