"""The event bus's direct acts (docs/events.md, "Direct acts"): a few known,
reversible reactions to a cloud alert that the broker carries out itself,
through the company's own cloud identity and its acts' caps (gcp.py
`act`, the related change), alongside the ticket the alert files.

A source's registry entry may list them (`direct`), each a `when` (the
event's type and exact facts, as a rule's) and an `act`:

  * `rollback_revision`, target `service`: an incident on a Cloud Run
    service whose newest revision is younger than `after_deploy` (default
    30 minutes) sends all its traffic back to the newest revision before it
    that was ready. No recent revision, or none ready before it: nothing.
  * `restart_service`, target `service`: a new revision with the same
    settings (Cloud Run's restart), for a crash-looping service.
  * `run_job`, target `job` (a Cloud Run job), or `run_scheduler_job`,
    target `job` (a Cloud Scheduler job): run a failed scheduled job again.
  * `snooze_alert`, target `policy`: turn a flapping alert policy off for
    `hours` (at most 24), then on again; the broker turns it back on itself.

The targets come from the incident's own resource labels and its condition
(service, revision, region, job, policy number), never from its text, and
never reach the store. A business's `defer_minutes` (EXAMPLECO 15: its own
automation goes first) holds each act until the alert has been open that
long; before acting then, the broker reads the incident's state again
through the identity, and an alert that closed, or whose state cannot be
read, is left to its ticket. Money, secrets, sign-ins, legal and outward
events are never acted on: a direct act's `when` that names money, or one
on a source of any class but work, is refused at start, and the router
never acts on an event a money rule matched or whose facts say money.

Every act is recorded as the alert's `event.acted` `direct` (its verb, its
result: done, refused, failed or skipped, and why), and the ticket filed
alongside says what the lab did, or why it did nothing, so a ghost carries
on from there. A refusal or a failure is never retried by the broker: the
ticket is the fallback. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone

__all__ = ["DirectRule", "DirectActs", "parse_direct", "targets_of", "VERBS", "TARGETS", "DEFAULT_AFTER_DEPLOY", "MAX_SNOOZE_HOURS"]

VERBS = {"rollback_revision": "service", "restart_service": "service", "run_job": "job", "run_scheduler_job": "job", "snooze_alert": "policy"}
TARGETS = ("service", "job", "policy")
DEFAULT_AFTER_DEPLOY = 1800
MAX_SNOOZE_HOURS = 24
MAX_DIRECT = 10
MONITORING = "https://monitoring.googleapis.com/v3"
RUN = "https://run.googleapis.com/v2"
READ_SCOPE = "https://www.googleapis.com/auth/cloud-platform.read-only"
_NAME_RE = re.compile(r"[a-z]([-a-z0-9]{0,61}[a-z0-9])?")
_REGION_RE = re.compile(r"[a-z]{2,12}-[a-z]{2,12}[0-9]{1,2}")
_POLICY_RE = re.compile(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/alertPolicies/([0-9]{1,30})(?:/conditions/[0-9]{1,30})?")
_PROJECT_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_INCIDENT_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
_DATABASE_ID_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]:[a-z][a-z0-9-]{0,97}")
_DATABASE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$-]{0,62}")
_DURATION_RE = re.compile(r"([1-9][0-9]{0,3})(m|h)")


@dataclass(frozen=True)
class DirectRule:
    types: tuple
    facts: tuple            # ((name, value), ...): every one must match
    verb: str
    target: str
    after_deploy: int = DEFAULT_AFTER_DEPLOY
    hours: int = 0

    def matches(self, kind: str, facts: dict) -> bool:
        if self.types and kind not in self.types:
            return False
        return all(facts.get(name) == value for name, value in self.facts)


def parse_direct(raw, where: str, allowed_facts, kind_re, fact_value_re, error) -> tuple:
    """A source's `direct` list, or raise `error` naming the line."""
    if not isinstance(raw, list) or len(raw) > MAX_DIRECT:
        raise error(f"{where}.direct: a list of at most {MAX_DIRECT}")
    out = []
    for n, entry in enumerate(raw):
        at = f"{where}.direct[{n}]"
        if not isinstance(entry, dict) or set(entry) != {"when", "act"} or not isinstance(entry["when"], dict) or not isinstance(entry["act"], dict):
            raise error(f"{at}: {{\"when\": {{type, facts}}, \"act\": {{verb, target, ...}}}}")
        when, act = entry["when"], entry["act"]
        if set(when) - {"type", "facts"} or "type" not in when:
            raise error(f"{at}.when: a type, and facts if any (a direct act never matches every event)")
        types = when["type"] if isinstance(when["type"], list) else [when["type"]]
        if not types or len(types) > 5 or not all(isinstance(t, str) and kind_re.fullmatch(t) for t in types):
            raise error(f"{at}.when.type: one or a list of at most 5 types")
        if any(t.endswith(".closed") for t in types):
            raise error(f"{at}.when.type: an act answers something that opened, never a close")
        facts = when.get("facts", {})
        if not isinstance(facts, dict) or len(facts) > 8 or not all(
                isinstance(k, str) and k in allowed_facts and isinstance(v, str) and fact_value_re.fullmatch(v) for k, v in facts.items()):
            raise error(f"{at}.when.facts: at most 8 of {', '.join(allowed_facts)}, each a short value")
        if facts.get("kind") == "money":
            raise error(f"{at}.when.facts: money is never acted on")
        verb = act.get("verb")
        if verb not in VERBS:
            raise error(f"{at}.act.verb: one of {', '.join(VERBS)}")
        keys = {"verb", "target"} | ({"after_deploy"} if verb == "rollback_revision" else set()) | ({"hours"} if verb == "snooze_alert" else set())
        if set(act) - keys:
            raise error(f"{at}.act: {', '.join(sorted(keys))}")
        if act.get("target") != VERBS[verb]:
            raise error(f"{at}.act.target: {VERBS[verb]} (from the incident's own resource)")
        after = DEFAULT_AFTER_DEPLOY
        if "after_deploy" in act:
            found = _DURATION_RE.fullmatch(act["after_deploy"]) if isinstance(act["after_deploy"], str) else None
            after = int(found.group(1)) * (60 if found.group(2) == "m" else 3600) if found else 0
            if not 300 <= after <= 6 * 3600:
                raise error(f"{at}.act.after_deploy: like 30m, from 5m to 6h")
        hours = act.get("hours", 0)
        if verb == "snooze_alert" and (not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= MAX_SNOOZE_HOURS):
            raise error(f"{at}.act.hours: 1 to {MAX_SNOOZE_HOURS}")
        out.append(DirectRule(tuple(types), tuple(sorted(facts.items())), verb, act["target"], after, hours if verb == "snooze_alert" else 0))
    return tuple(out)


def targets_of(incident: dict) -> dict:
    """What a direct act may name, from an incident's resource labels and its
    condition's name: never from its text. Only names of their shape."""
    resource = incident.get("resource") if isinstance(incident.get("resource"), dict) else {}
    labels = resource.get("labels") if isinstance(resource.get("labels"), dict) else {}
    kind = resource.get("type")
    out = {}
    project = incident.get("scoping_project_id") or labels.get("project_id")
    if isinstance(project, str) and _PROJECT_RE.fullmatch(project):
        out["project"] = project
    region = labels.get("location")
    if isinstance(region, str) and _REGION_RE.fullmatch(region):
        out["region"] = region
    for name, label in (("service", "service_name"), ("revision", "revision_name")):
        value = labels.get(label) if kind == "cloud_run_revision" else None
        if isinstance(value, str) and _NAME_RE.fullmatch(value):
            out[name] = value
    job = labels.get("job_name") if kind == "cloud_run_job" else labels.get("job_id") if kind == "cloud_scheduler_job" else None
    if isinstance(job, str) and _NAME_RE.fullmatch(job):
        out["job"] = job
    condition = incident.get("condition") if isinstance(incident.get("condition"), dict) else {}
    found = _POLICY_RE.fullmatch(str(condition.get("name") or ""))
    if found:
        out["policy"] = found.group(1)
    incident_id = incident.get("incident_id")
    if isinstance(incident_id, str) and _INCIDENT_RE.fullmatch(incident_id):
        out["incident"] = incident_id
    # A Cloud SQL alert: its instance (the resource's `database_id`, project:instance) and, when the
    # metric names it, the database inside it that is under load. For the ticket's words, never an act.
    instance = labels.get("database_id") if kind == "cloudsql_database" else None
    if isinstance(instance, str) and _DATABASE_ID_RE.fullmatch(instance):
        out["instance"] = instance
    metric = incident.get("metric") if isinstance(incident.get("metric"), dict) else {}
    metric_labels = metric.get("labels") if isinstance(metric.get("labels"), dict) else {}
    database = metric_labels.get("database") or metric_labels.get("database_name")
    if isinstance(database, str) and _DATABASE_RE.fullmatch(database):
        out["database"] = database
    return out


def _moment(value) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (found if found.tzinfo else found.replace(tzinfo=timezone.utc)).timestamp()


def _ready(revision: dict) -> bool:
    for condition in revision.get("conditions") or []:
        if isinstance(condition, dict) and condition.get("type") == "Ready":
            return condition.get("state") == "CONDITION_SUCCEEDED"
    return False


class DirectActs:
    """Carries out one planned direct act (the module's docstring). `act`
    and `token` are gcp.act and gcp.access_token; `http` relay's _http."""

    def __init__(self, act, token, http, clock, refused=(), unavailable=()):
        self.act, self.token, self.http, self.clock = act, token, http, clock
        self.refused, self.unavailable = tuple(refused), tuple(unavailable)

    def _get(self, business: str, url: str) -> tuple:
        headers = {"Authorization": f"Bearer {self.token(business, (READ_SCOPE,))}", "Accept": "application/json", "User-Agent": "agent-broker"}
        status, raw = self.http("GET", url, headers, None, 20.0, 1 << 20)
        try:
            return status, json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            return status, {}

    def still_open(self, business: str, plan: dict) -> tuple:
        """(True | False | None, why): the incident's state read again
        through the identity (Cloud Monitoring's alerts); None when it
        cannot be read."""
        targets = plan.get("targets") or {}
        project, incident = targets.get("project"), targets.get("incident")
        if not project or not incident:
            return None, "the incident cannot be named to read it again"
        try:
            status, answer = self._get(business, f"{MONITORING}/projects/{project}/alerts/{urllib.parse.quote(incident, safe='.-_')}")
        except self.unavailable as error:
            return None, f"no cloud identity ({getattr(error, 'reason', 'unavailable')})"
        except OSError:
            return None, "Cloud Monitoring did not answer"
        state = str(answer.get("state") or "").upper() if status == 200 and isinstance(answer, dict) else ""
        if state == "OPEN":
            return True, ""
        if state == "CLOSED":
            return False, "the alert closed before the lab's turn"
        return None, f"the incident's state could not be read (Cloud Monitoring answered {status})"

    def last_good(self, business: str, plan: dict) -> tuple:
        """(the revision to roll back to, or None, why): the service's newest
        revision must be younger than `after_deploy`, and the one to go back
        to is the newest before it that was ready."""
        targets = plan.get("targets") or {}
        project, region, service = targets.get("project"), targets.get("region"), plan["target"]
        if not project or not region:
            return None, "the incident names no project or region for the service"
        try:
            status, answer = self._get(business, f"{RUN}/projects/{project}/locations/{region}/services/{service}/revisions?pageSize=50")
        except self.unavailable as error:
            return None, f"no cloud identity ({getattr(error, 'reason', 'unavailable')})"
        except OSError:
            return None, "Cloud Run did not answer"
        if status != 200 or not isinstance(answer.get("revisions"), list):
            return None, f"the service's revisions could not be read (Cloud Run answered {status})"
        revisions = sorted(((at, r) for r in answer["revisions"] if isinstance(r, dict) and (at := _moment(r.get("createTime"))) is not None),
                           key=lambda pair: pair[0], reverse=True)
        if not revisions:
            return None, "the service has no revisions to go back to"
        newest_at, _newest = revisions[0]
        if self.clock() - newest_at > plan.get("after_deploy", DEFAULT_AFTER_DEPLOY):
            return None, f"no new revision in the last {plan.get('after_deploy', DEFAULT_AFTER_DEPLOY) // 60} minutes: not a bad deploy"
        for _at, revision in revisions[1:]:
            name = str(revision.get("name") or "").rsplit("/", 1)[-1]
            if _ready(revision) and _NAME_RE.fullmatch(name) and name.startswith(service + "-"):
                return name, ""
        return None, "no ready revision before the newest one"

    def run(self, business: str, plan: dict, deferred: bool) -> dict:
        """Carry out one plan. {"result": done | refused | failed | skipped,
        "reason", "did", "undo_at"}."""
        if deferred:
            still, why = self.still_open(business, plan)
            if still is not True:
                return {"result": "skipped", "reason": why}
        verb, target = plan["verb"], plan["target"]
        targets = plan.get("targets") or {}
        args, gverb = {}, verb
        if verb == "rollback_revision":
            revision, why = self.last_good(business, plan)
            if revision is None:
                return {"result": "skipped", "reason": why}
            args = {"region": targets.get("region"), "revision": revision}
        elif verb in ("restart_service", "run_job", "run_scheduler_job"):
            args = {"region": targets.get("region")}
        elif verb == "snooze_alert":
            gverb, args = "set_alert_policy_enabled", {"enabled": False}
        return self._act(business, gverb, target, args, plan["key"], undo_at=(self.clock() + plan["hours"] * 3600) if verb == "snooze_alert" else None)

    def restore(self, business: str, plan: dict) -> dict:
        """A snoozed alert policy on again."""
        return self._act(business, "set_alert_policy_enabled", plan["target"], {"enabled": True}, plan["key"] + "-on")

    def _act(self, business: str, verb: str, target: str, args: dict, key: str, undo_at=None) -> dict:
        try:
            answer = self.act(business, verb, target, args, actor="event-bus", key=key)
        except self.refused as error:
            return {"result": "refused", "reason": str(getattr(error, "why", "") or error)[:120]}
        except self.unavailable as error:
            return {"result": "failed", "reason": f"no cloud identity ({str(getattr(error, 'reason', '') or 'unavailable')[:60]})"}
        except Exception as error:  # noqa: BLE001 - an act that broke is a failure the ticket carries
            return {"result": "failed", "reason": type(error).__name__[:60]}
        if not isinstance(answer, dict) or not (200 <= int(answer.get("status") or 200) < 300) or str(answer.get("did", "")).startswith("nothing"):
            return {"result": "failed", "reason": f"Google refused it ({str((answer or {}).get('reason') or (answer or {}).get('status'))[:40]})"}
        return {"result": "done", "reason": "", "did": str(answer.get("did") or "")[:160], **({"undo_at": undo_at} if undo_at else {})}


def plan_key(source: str, delivery: str, verb: str) -> str:
    """The act's key at gcp.act: the same alert's same act is one act."""
    return "ev-" + hashlib.sha256(f"{source}\n{delivery}\n{verb}".encode()).hexdigest()[:32]
