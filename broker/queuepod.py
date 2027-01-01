"""The merge queue's pod at the account broker (docs/security.md, "The merge queue's pod").

The merge queue lands changes on the lab forge (mergequeue/forge_main.py). It
holds no login of this broker's. It proves which pod it is with the projected
ServiceAccount token Kubernetes mounts into it, made out to this broker's
audience, which the broker checks with the API server's TokenReview (the same
review the desk's pod and the shift controller pass, deskservice.TokenReviewer):
authenticated for that audience, exactly the configured ServiceAccount in the
configured namespace, bound to one pod.

The token says only which pod asks. For which repositories, and on which
routes, is this broker's own configuration (BROKER_QUEUE_POD_CONFIG), and each
route refuses a repository that is not among them.

    {"businesses": {"<name>": {"namespace", "service_account", "audience",
                               "repositories": [...], "routes": [...], "time_zone"?, "control_repositories"?: [...]}},
     "api_server"?}

`control_repositories`: those of `repositories` that are control repositories of
the business (its own, and another the lab's forge holds) and may land on the
reviews their own runs wrote (broker.py `verdict_read`). One not named here is
given no reviews at all, never another's.

Routes: ROUTES. One of them is served here:

    POST /v1/forge/person-landed   Authorization: Bearer <the pod's projected token>
    {"schema": 1, "key": "forge:<repo>!<lab PR>", "sha": <the commit on main>,
     "approved": <the head they approved>, "by", "title", "at": <unix seconds>}
    -> 200 {"schema": 1, "key", "sha"}   the line is in the store, for the company's channel
    -> 400, 403; 404 when no merge queue is configured; 503 when the API server
       or the store cannot be used: ask again

And one that only reads:

    POST /v1/sessions/owners-change   {"schema": 1, "repo": <the business's own control repository>, "branch": "schedule-edit/<job>-<choice>"}
    -> 200 {"schema": 1, "branch", "choice": {id, kind, detail, state, at, owner, own_hand, newest} or null}, from the store

What an owner chose on the Schedules screen, which the lane makes again from main's own file before it lands it
(scripts/agentlib/approvals.py `_not_an_owners`).

A listed person's Approve on the forge is their merge. Whoever holds the
forge's admin login could write such a review in their name, so every landing
on one is a must-see line (`keeper.notice`, kind `person_landed`), keyed by the
commit: asked twice is said once.

The review of a token is remembered for KEEP_SECONDS by its hash. Never a
token in the log. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from deskservice import SA_CA_FILE, SA_TOKEN_FILE, DeskServiceConfig, TokenReviewer

__all__ = ["ROUTES", "PERSON_LANDED_ROUTE", "MAX_LANDED_BODY", "OWNERS_CHANGE_ROUTE", "MAX_OWNERS_CHANGE_BODY", "QueuePod", "QueueConfig", "QueueConfigError", "QueueDesk", "parse_queue_config", "read_landed",
           "landed_event"]

PERSON_LANDED_ROUTE = "/v1/forge/person-landed"
OWNERS_CHANGE_ROUTE = "/v1/sessions/owners-change"
ROUTES = ("verdict", "person_landed", "owners_change", "pins_may_land", "pin_round")      # the last is the pin bot's own pod's (forgepins.py)
MAX_OWNERS_CHANGE_BODY = 1024
MAX_LANDED_BODY = 4096
KEEP_SECONDS = 60
_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_AUDIENCE_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,120}")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_KEY_RE = re.compile(r"forge:([A-Za-z0-9][A-Za-z0-9._-]{0,99})!([1-9][0-9]{0,9})")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_PERSON_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,38}")
FIELDS = {"schema", "key", "sha", "approved", "by", "title", "at"}


class QueueConfigError(ValueError):
    pass


@dataclass(frozen=True)
class QueueSite:
    """One business's merge queue."""
    business: str
    namespace: str
    service_account: str
    audience: str            # this broker's, never the API server's
    repositories: tuple
    routes: tuple
    time_zone: str = "UTC"
    control_repositories: tuple = ()


@dataclass(frozen=True)
class QueuePod:
    """Who asks, once proven."""
    business: str
    repositories: tuple
    pod: str
    time_zone: str = "UTC"
    control_repositories: tuple = ()


@dataclass(frozen=True)
class QueueConfig:
    sites: dict
    api_server: str = "https://kubernetes.default.svc"
    token_file: str = SA_TOKEN_FILE
    ca_file: str = SA_CA_FILE


def parse_queue_config(text: str, businesses) -> QueueConfig:
    """A mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise QueueConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) - {"businesses", "api_server"} or not isinstance(data.get("businesses"), dict):
        raise QueueConfigError('{"businesses": {...}, "api_server"?: "https://..."}')
    api = data.get("api_server", "https://kubernetes.default.svc")
    if not isinstance(api, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", api):
        raise QueueConfigError("api_server: the API server's https address")
    sites, audiences, pods = {}, set(), set()
    for name, entry in data["businesses"].items():
        where = f"businesses.{name}"
        if name not in businesses:
            raise QueueConfigError(f"{where}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"namespace", "service_account", "audience", "repositories", "routes", "time_zone", "control_repositories"}:
            raise QueueConfigError(f"{where}: {{namespace, service_account, audience, repositories, routes, time_zone?, control_repositories?}}")
        for part in ("namespace", "service_account"):
            if not isinstance(entry.get(part), str) or not _NAME_RE.fullmatch(entry[part]):
                raise QueueConfigError(f"{where}.{part}: a name in the cluster")
        audience, repositories, routes, zone = entry.get("audience"), entry.get("repositories"), entry.get("routes"), entry.get("time_zone", "UTC")
        if not isinstance(audience, str) or not _AUDIENCE_RE.fullmatch(audience) or audience in ("https://kubernetes.default.svc", "kubernetes") or audience in audiences:
            raise QueueConfigError(f"{where}.audience: the broker's own audience, one for each business, never the API server's")
        if (entry["namespace"], entry["service_account"]) in pods:       # its pod could ask for a token of either audience
            raise QueueConfigError(f"{where}: each business's merge queue runs as a service account of its own")
        if not isinstance(repositories, list) or not all(isinstance(r, str) and _REPO_RE.fullmatch(r) for r in repositories):
            raise QueueConfigError(f"{where}.repositories: the names of the repositories it may speak for")
        controls = entry.get("control_repositories", [])
        if not isinstance(controls, list) or not all(isinstance(r, str) and r in repositories for r in controls) or len(set(controls)) != len(controls):
            raise QueueConfigError(f"{where}.control_repositories: those of its repositories that land on their own runs' reviews")
        if not isinstance(routes, list) or not routes or not all(r in ROUTES for r in routes):
            raise QueueConfigError(f"{where}.routes: some of {', '.join(ROUTES)}")
        try:
            ZoneInfo(zone)
        except (KeyError, ValueError, TypeError, OSError):
            raise QueueConfigError(f"{where}.time_zone: a time zone's name") from None
        audiences.add(audience)
        pods.add((entry["namespace"], entry["service_account"]))
        sites[name] = QueueSite(name, entry["namespace"], entry["service_account"], audience, tuple(repositories), tuple(routes), zone, tuple(controls))
    return QueueConfig(sites, api)


@dataclass
class QueueDesk:
    """The configuration and the reviewer. No configuration: no merge queue is let in."""
    config: QueueConfig | None = None
    review_send: object = None         # TokenReviewer's send; tests give a stand-in
    clock: object = time.time
    _reviewer: object = None
    _reviewed: dict = field(default_factory=dict)      # sha256(token) -> (site, pod, until)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reviewer(self) -> TokenReviewer:
        if self._reviewer is None:
            cfg = self.config
            self._reviewer = TokenReviewer(DeskServiceConfig({}, cfg.api_server, cfg.token_file, cfg.ca_file), send=self.review_send)
        return self._reviewer

    def who(self, token: str, route: str) -> tuple:
        """(QueuePod, None), or (None, why not). `unavailable`: the API server could not be asked."""
        if self.config is None:
            return None, "no_queue_config"
        now, key = self.clock(), hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
        with self._lock:
            for old in [k for k, v in self._reviewed.items() if v[2] <= now]:
                del self._reviewed[old]
            site, pod, _ = self._reviewed.get(key) or (None, None, 0)
        why = "not_a_merge_queue"
        for each in self.config.sites.values() if site is None else ():
            found, refused = self.reviewer().review(token, each)
            if found is not None:
                site, pod = each, found["pod_name"]
                with self._lock:
                    if len(self._reviewed) < 256:
                        self._reviewed[key] = (site, pod, now + KEEP_SECONDS)
                break
            if refused == "unavailable":
                return None, "unavailable"
            if refused not in ("not_authenticated", "wrong_audience"):
                why = refused
        if site is None:
            return None, why
        if route not in site.routes:
            return None, "route_not_allowed"
        return QueuePod(site.business, site.repositories, pod, site.time_zone, site.control_repositories), None


def read_landed(body: bytes) -> dict | None:
    """The landing it tells of: {repo, number, sha, approved, by, title, at}, or None for anything else."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != FIELDS or data["schema"] != 1 or isinstance(data["schema"], bool):
        return None
    if not all(isinstance(data[name], str) for name in ("key", "sha", "approved", "by", "title")):
        return None
    key = _KEY_RE.fullmatch(data["key"])
    at = data["at"]
    if (key is None or not _SHA_RE.fullmatch(data["sha"]) or not _SHA_RE.fullmatch(data["approved"]) or not _PERSON_RE.fullmatch(data["by"])
            or len(data["title"]) > 300 or isinstance(at, bool) or not isinstance(at, int) or not 1_600_000_000 < at < 4_000_000_000):
        return None
    return {"repo": key.group(1), "number": int(key.group(2)), "sha": data["sha"], "approved": data["approved"], "by": data["by"], "title": data["title"], "at": at}


def says_landed(events: list) -> bool:
    """Is one of these the line `landed_event` makes, by its key, its kind or its words? The tick relays events too, and may not write that one."""
    def part(event, name): return event.get(name) if isinstance(event.get(name), dict) else {}
    return any(str(part(e, "source").get("key")).startswith("keeper/notice/person_landed/") or part(e, "payload").get("kind") == "person_landed"
               or "personsapprove" in "".join(c for c in str(part(e, "payload").get("line")).lower() if "a" <= c <= "z") for e in events)       # what the store strips hides nothing


def landed_event(landed: dict, time_zone: str = "UTC") -> dict:
    """The must-see line, the same each time it is asked for (the store keeps
    one event a key, and refuses other content under it). The head, the commit
    and the time come first and never fall off; names are cut before them. The
    title is a ghost's words, last, and cut first. All three are letters and
    digits alone: a dot or a colon would let a channel make a link of them."""
    when = datetime.fromtimestamp(landed["at"], timezone.utc)
    date = when.strftime("%Y-%m-%d")
    title, repo, by = (" ".join("".join(c if c.isalnum() or c in ",'-" else " " for c in landed[k]).split()) for k in ("title", "repo", "by"))
    line = (f"Landed on a person's Approve, {when.astimezone(ZoneInfo(time_zone)).strftime('%b %d %H:%M %Z')}: head {landed['approved'][:8]} as {landed['sha'][:8]}, "
            f"{repo[:40]} {landed['number']}, by {by[:24]}. {title}")
    return {"type": "keeper.notice", "session": {"anchor": "keeper:cards", "kind": "keeper", "title": "The card keeper"},
            "occurred_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "keeper", "key": f"keeper/notice/person_landed/{date}/{landed['sha']}"}, "class": "index",
            "payload": {"kind": "person_landed", "date": date, "of": landed["sha"], "line": line[:160]}}
