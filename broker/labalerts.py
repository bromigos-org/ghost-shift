"""The lab's alerts, into the event bus (docs/events.md, "Lab alerts";
docs/events-registry.md, `lab-alerts`).

Until 2026-12-12 the lab's Alertmanager had no receiver that sent anywhere:
its CI queue alarm fired from 09:08 Pacific and nobody saw it, and the shift
doctor, which reads the alarms through Prometheus, only does so when a tick
starts it. Now Alertmanager posts every warning and critical alert to the
broker's webhook port (its own port, BROKER_WEBHOOK_PORT, which the lab lets
in from Alertmanager's pods and Plane's worker only) at
`/v1/alertmanager/<business>`, its webhook format version 4. The listener
takes it only when

  * the business has an `alertmanager` source in its event registry (relay.py,
    `arrives: lab`) that is on;
  * if the business has a token file (`<key dir>/<business>/alertmanager_token`),
    the request carries it as `Authorization: Bearer <token>` (compared in
    constant time). Without the file the lab's network policy is the gate;
  * the body is one JSON object of version 4.

Each group of alerts (at most MAX_ALERTS alerts a request) becomes one event.
An alert about a workload (`workload_of`: a Job or CronJob, an Argo CD app, a
Deployment, StatefulSet or DaemonSet, a Deployment's pod) is grouped by its
namespace and that workload, whatever its name, so BackupMissing,
BackupFailedTwice and KubeJobFailed about one backup are one ticket that names
every alert in it (2026-12-19 to 12-22: three tickets for one failed backup,
none of which held its alerts together); any other alert by its name and
namespace, as the lab's route groups them. Type
`alert.firing` while any of its alerts fires, else `alert.resolved`, subject
`alert/group-<group key>`, delivery `am-<group key>-<its start>` (and
`-resolved`), so Alertmanager's repeats are the store's `duplicate` and route
nothing twice, and a group is one ticket however many alerts it holds. An old
alert never swallows a new one (2026-12-18: two failed Jobs kept from November
held KubeJobFailed in the gateway's namespace open, and its backup failed with
no ticket): another job is another group, and a group's start is that of its
latest spell (`spell_start`), not of the oldest alert still firing.
Facts are only the allowed labels (relay.FACTS `alertmanager`): the alert's
name (`alertname`), its workload (`job`, or `workload` as "<kind> <name>"),
never a summary, a description or any other label. A workload's group is told
one alert name at a time (one event each, under the workload's subject), so
each name keeps its own severity and resolves on its own; the ticket holds
them together (eventtickets.py `firing`, the router's merged facts). An alert whose `company` label or
namespace names another of this broker's businesses is that business's and
skipped here, and so is one in a namespace the source skips
(`skip_namespaces`: another company's workloads in the same lab).

Tickets kept from before (one per alert, `alert/<fingerprint>`, or one per
alert name and job) are folded into one per group by the router's watch
(`regroup`, eventtickets.py), and those of a skipped namespace dropped: a
flood heals by itself.

Appended to the store, each new event goes to the router (relay.Router),
which does what the source's rules name: a `ticket` in the repository the
source maps (one per group; its resolve closes it or notes it, as for a
cloud incident), and for a money alert (`kind: money`)
the founders' money notice (their Slack or Discord channel) and a money item.
A repeat the store answers `duplicate` routes nothing, but tells the router
its group still fires, and the router's watch (`alert_watch`) keeps the ticket
of a group that still fires from sitting unnoticed: it reopens it, or holds it
in Shipping after a merge that did not clear the alert, and closes it once
the alert resolves. A store that is away is a 503, so Alertmanager sends
again. Every decision is one log line, never the body or the token. Standard
library only.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

from relay import KIND_VALUE_RE, LAB_KINDS, append, store_event

__all__ = ["AlertsAtStart", "LabAlerts", "alert_items", "alerts_now", "workload_of", "group_of_ticket", "subject_of", "ROUTE_RE", "MAX_ALERTS", "TOKEN_FILE"]

ROUTE_RE = re.compile(r"/v1/alertmanager/([a-z0-9][a-z0-9-]{0,40})")
TOKEN_FILE = "alertmanager_token"
MAX_ALERTS = 50
STATES = ("firing", "resolved")
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{16}")
_ALERTNAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_:]{0,79}")
_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
_TOKEN_RE = re.compile(r"[!-~]{16,256}")
# Alertmanager's times: RFC 3339, with or without fractions; its "zero" end is year 1.
_TIME_RE = re.compile(r"(20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})")

OK = (200, {"status": "ok"})
NOT_FOUND = (404, {"error": "not found"})
NOT_ALLOWED = (405, {"error": "method not allowed"})
FORBIDDEN = (403, {"error": "forbidden"})
BAD = (400, {"error": "not an Alertmanager webhook of version 4"})
AWAY = (503, {"error": "the store is away; send again"})


def _when(value) -> datetime | None:
    found = _TIME_RE.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        return None
    zone = found.group(3)
    try:
        at = datetime.strptime(found.group(1), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    if zone == "Z":
        return at.replace(tzinfo=timezone.utc)
    sign = 1 if zone[0] == "+" else -1
    offset = sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return datetime.fromtimestamp(at.replace(tzinfo=timezone.utc).timestamp() - offset, timezone.utc)


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _label(labels: dict, name: str) -> str:
    value = labels.get(name)
    return value if isinstance(value, str) and _LABEL_RE.fullmatch(value) else ""


SEVERITY_RANK = {"critical": 3, "warning": 2, "info": 1, "none": 0}


# A CronJob's Jobs are its name and a number (its minute since 1970; a run asked for by hand,
# `-after-<seconds>`): one job, however many runs.
_RUN_RE = re.compile(r"(?:-after)?-[0-9]{8,}")
# Alerts that start within this long of each other are one spell of a group (a nightly job that
# fails each night is one); an older one that merely still fires is not part of the new spell.
SPELL_GAP = 2 * 86400


def job_of(labels: dict) -> str:
    """The job an alert is about, without its run: the `cronjob` label, else
    `job_name` (kube-state-metrics; its `job` is the scrape's), or ''."""
    job = _label(labels, "cronjob") or _label(labels, "job_name")
    found = _RUN_RE.search(job)
    return job[:found.start()] if found and found.end() == len(job) and found.start() else job


def spell_start(starts: list) -> datetime:
    """When the newest spell of a group's alerts began: back from the newest
    start, as long as the next older one is within SPELL_GAP."""
    newest, *older = sorted(starts, reverse=True)
    for at in older:
        if (newest - at).total_seconds() > SPELL_GAP:
            break
        newest = at
    return newest


# A Deployment's pod: its name, its ReplicaSet's hash and its own five characters, both
# of Kubernetes' safe alphabet (no vowels, no 0, 1 or 3); a StatefulSet's: its name and ordinal.
_SAFE = "bcdfghjklmnpqrstvwxz2456789"
_JOB_POD_RE = re.compile(r"([a-z0-9][a-z0-9.-]{0,62}?)(-after)?-([0-9]{8,10})-[a-z0-9]{5}")
# A CronJob's run is named for its scheduled minute (or, run by hand, `-after-<second>`): a number
# close to now. A ReplicaSet's hash may be all digits too, but is never such a time.
JOB_RUN_WINDOW_DAYS = 90
_DEPLOYMENT_POD_RE = re.compile(rf"([a-z0-9][a-z0-9-]{{0,62}}?)-[{_SAFE}]{{6,10}}-[{_SAFE}]{{5}}")
# Workload kinds an alert's labels may name, first present wins after a job and an Argo CD app.
WORKLOAD_LABELS = ("deployment", "statefulset", "daemonset")
WORKLOAD_KINDS = ("job", "app", *WORKLOAD_LABELS)


def argo_alert(name: str) -> bool:
    """An Argo CD alert (ArgoCDSyncFailed, ArgoCDAppStuck, ...): its `name` label is the app."""
    return name.casefold().startswith("argocd")


def _run_of(pod: str, now: float | None) -> str:
    """The CronJob a run's pod belongs to (`<cronjob>-<minute>-<5>`), or ''."""
    found = _JOB_POD_RE.fullmatch(pod)
    if not found:
        return ""
    if now is None:
        return found.group(1)
    when = int(found.group(3)) * (1 if found.group(2) else 60)
    return found.group(1) if abs(when - now) <= JOB_RUN_WINDOW_DAYS * 86400 else ""


def workload_of(labels: dict, name: str = "", now: float | None = None) -> tuple:
    """(kind, name, namespace) of the workload an alert is about, or ('', '', '').
    First present wins: the job (`job_of`); for an Argo CD alert, the app (its
    `name` label) in the app's own namespace (`dest_namespace`, else the alert's);
    a `deployment`, `statefulset` or `daemonset` label; a pod of a CronJob's
    run (that job) or of a Deployment (its ReplicaSet hash stripped: that
    Deployment), never the kube-state-metrics pod that measured it. The
    namespace is '' when it is the alert's."""
    job = job_of(labels)
    if job:
        return "job", job, ""
    if argo_alert(name) and _label(labels, "name"):
        return "app", _label(labels, "name"), _label(labels, "dest_namespace")
    for kind in WORKLOAD_LABELS:
        if _label(labels, kind):
            return kind, _label(labels, kind), ""
    pod = _label(labels, "pod")
    if _label(labels, "container") == "kube-state-metrics" or "kube-state-metrics" in pod:
        return "", "", ""           # its `pod` is the one that measured it (kube-state-metrics), not the one it is about
    run = _run_of(pod, now)
    if run:
        # A CronJob's run's pod (`<cronjob>-<minute>-<5>`): that job, as the run's KubeJobFailed names it.
        return "job", run, ""
    found = _DEPLOYMENT_POD_RE.fullmatch(pod)
    if found:
        # The same workload as an alert that names the Deployment: one group, one ticket.
        return "deployment", found.group(1), ""
    return "", "", ""


def workload_words(kind: str, name: str) -> str:
    """How a ticket names a workload: a job by its name, any other "<kind> <name>"."""
    return name if kind == "job" else f"{kind} {name}"


def workload_key(namespace: str, kind: str, name: str) -> str:
    """A workload group's key, 16 hex characters: its namespace and the workload,
    whatever the alerts' names (one ticket for one thing that is wrong)."""
    return hashlib.sha256("\n".join(("workload", namespace, kind, name)).encode("utf-8")).hexdigest()[:16]


def group_key(name: str, namespace: str, job: str = "") -> str:
    """A group's key, 16 hex characters: its alert name and namespace, as the
    lab's route groups them (Alertmanager `groupBy: [alertname, namespace]`),
    and the job an alert about one names."""
    return hashlib.sha256("\n".join((name, namespace, *([job] if job else []))).encode("utf-8")).hexdigest()[:16]


def group_subject(name: str, namespace: str, job: str = "") -> str:
    """The subject (and so the ticket) of a group of alerts."""
    return f"alert/group-{group_key(name, namespace, job)}"


def names_of(facts: dict) -> list:
    """Every alert name a group's facts name (`alerts`, else `alertname`), and
    MORE when `alerts` could not hold them all."""
    told = str(facts.get("alerts") or "").split(", ")
    names = {n for n in told if _ALERTNAME_RE.fullmatch(n)} | ({MORE} if re.fullmatch(r"\+[1-9][0-9]{0,2}", told[-1]) else set())
    return sorted(names | ({facts["alertname"]} if _ALERTNAME_RE.fullmatch(str(facts.get("alertname") or "")) else set()))


def merge_facts(kept: dict, new: dict) -> dict:
    """One workload's group, told in several webhooks (Alertmanager groups by alert
    name, so BackupMissing and BackupFailedTwice about one job come apart): its
    highest severity, every alert name, the most severe first, money when any is."""
    if not kept:
        return dict(new)
    merged = {**kept, **{k: v for k, v in new.items() if k not in ("alertname", "severity", "alerts", "kind", "state")}}
    if str(merged.get("workload") or "").startswith("app ") and merged.get("namespace") == "argocd":
        # An Argo CD app's own namespace, as any of its alerts told it, over Argo CD's.
        merged["namespace"] = next((f["namespace"] for f in (kept, new) if f.get("namespace") not in (None, "", "argocd")), "argocd")
    # The most severe first, then by name (as one webhook's group picks its first).
    best = min((kept, new), key=lambda f: (-SEVERITY_RANK.get(f.get("severity") or "", 0), str(f.get("alertname") or "")))
    if best.get("severity"):
        merged["severity"] = best["severity"]
    names = sorted((set(names_of(kept)) | set(names_of(new))) - {MORE})
    merged["alertname"] = best.get("alertname") or kept.get("alertname") or new.get("alertname")
    merged.pop("alerts", None)
    if len(names) > 1:
        merged["alerts"] = _names_fact(names)
    kinds = [f.get("kind") for f in (kept, new) if f.get("kind")]
    if kinds:
        merged["kind"] = "money" if "money" in kinds else kinds[0]
    return merged


def skipped_namespace(namespace: str, skip: tuple) -> bool:
    """True when the namespace is one the source skips (`skip_namespaces`,
    shell-style patterns like `*othercompany*`)."""
    return bool(namespace) and any(fnmatch.fnmatchcase(namespace, pattern) for pattern in skip)


_TICKET_GROUP_RE = re.compile(r"The lab alert ([a-zA-Z_:][a-zA-Z0-9_:]{0,99}) fired(?: \(severity [a-z]{1,20}\))?(?: in ([a-z0-9][a-z0-9.-]{0,62}))?"
                              r"(?: for the (job|app|deployment|statefulset|daemonset) ([A-Za-z0-9][A-Za-z0-9._-]{0,62}))?[.,] ")
_FINGERPRINT_SUBJECT_RE = re.compile(r"alert/(?:[0-9a-f]{16}|group-[0-9a-f]{16})")


def ticket_group(entry: dict):
    """(alert name, namespace, workload) of a kept lab-alert ticket, from the words
    its own code wrote (relay.lab_alert_ticket), or None for any other ticket.
    The workload is (kind, name), or () for none."""
    if not isinstance(entry.get("subject"), str) or not _FINGERPRINT_SUBJECT_RE.fullmatch(entry["subject"]):
        return None
    found = _TICKET_GROUP_RE.match(str((entry.get("ticket") or {}).get("why") or ""))
    if not found:
        return None
    return found.group(1), found.group(2) or "", ((found.group(3), found.group(4)) if found.group(3) else ())


group_of_ticket = ticket_group


def subject_of(group: tuple) -> str:
    """The subject of a group as `ticket_group` gives it: its workload's when it
    names one (a kept ticket for one alert about a job folds into the job's
    workload group), else its alert name's and namespace's."""
    name, namespace, workload = group
    if workload:
        # An Argo CD app is keyed by itself alone, as `alert_items` keys it.
        return f"alert/group-{workload_key('' if workload[0] == 'app' else namespace, *workload)}"
    return group_subject(name, namespace)


# The names a fact could not hold, as one stand-in: a webhook that told more names than fit
# (120 characters) counts as one more name firing, resolved only by such a webhook's resolve.
MORE = "+more"


def _names_fact(names: list) -> str:
    """The group's alert names, comma separated, as many as fit a fact (120
    characters), then `+<how many more>` when they did not all fit."""
    out, kept = "", 0
    for n, name in enumerate(names):
        joined = f"{out}, {name}" if out else name
        left = len(names) - n - 1
        if len(joined) + (len(f", +{left}") if left else 0) > 120:
            break
        out, kept = joined, n + 1
    return out + (f", +{len(names) - kept}" if kept < len(names) else "")


def _group_item(group: tuple, these: list, now: float) -> dict:
    """The relay-shaped item of a group, from `these` of its alerts (those firing, else all)."""
    status = "firing" if any(a["status"] == "firing" for a in these) else "resolved"
    started = spell_start([a["started"] for a in these])
    ended = [a["ended"] for a in these if a["ended"] is not None]
    at = started if status == "firing" else (max(ended) if ended else datetime.fromtimestamp(now, timezone.utc))
    # Its first alert: the most severe, then by name; the severity and names of `these` alone (a
    # resolved alert never makes one that still fires more severe).
    first = min(these, key=lambda a: (-SEVERITY_RANK.get(a["severity"], 0), a["name"]))["name"]
    names = sorted({a["name"] for a in these})
    facts = {"alertname": first, "state": status}
    severity = max((a["severity"] for a in these if a["severity"]), key=lambda v: SEVERITY_RANK.get(v, 0), default="")
    if group[0] == "workload":
        _w, keyed, kind, workload, _name = group
        job, named = (workload, "") if kind == "job" else ("", workload_words(kind, workload))
        key = workload_key(keyed, kind, workload)
        # An app's namespace, as its own alerts tell it: the app's own where one does (`dest_namespace`).
        namespace = keyed or next((a["namespace"] for a in these if a["namespace"] != "argocd"), these[0]["namespace"])
        subject = f"alert/group-{key}"
    else:
        _a, _name, namespace = group
        job = named = ""
        key = group_key(first, namespace)
        subject = group_subject(first, namespace)
    for name, value in (("severity", severity), ("namespace", namespace), ("job", job), ("workload", named),
                        ("repo", next((a["repo"] for a in these if a["repo"]), "")),
                        ("company", next((a["company"] for a in these if a["company"]), ""))):
        if value:
            facts[name] = value
    # Its kind of `these` alone: a resolved money alert never sends one that still fires to the money rule.
    kinds = [a["kind"] for a in these if a["kind"]]
    if kinds:
        facts["kind"] = "money" if "money" in kinds else kinds[0]
    # A workload's alert names come in webhooks of their own (Alertmanager groups by name): each
    # is its own delivery, so the store takes the second name's too; a repeat is still `duplicate`.
    # Its severity too: the same alert told again more severe is news (its ticket is said again).
    told = ("-" + hashlib.sha256(",".join([*names, severity]).encode("utf-8")).hexdigest()[:6] if group[0] == "workload"
            else "-critical" if severity == "critical" else "")
    delivery = f"am-{key}-{started.strftime('%Y%m%dT%H%M%SZ')}{told}" + ("-resolved" if status == "resolved" else "")
    return {"type": f"alert.{status}", "subject": subject, "delivery": delivery, "at": _iso(at), "facts": facts}


def alert_items(data, now: float, others: tuple = (), skip: tuple = (), most: int = MAX_ALERTS) -> tuple:
    """(the relay-shaped items of an Alertmanager webhook, one per group of its
    alerts, and how many alerts were skipped). `others`: this broker's other
    businesses, whose alerts are theirs.

    One item per group, not per alert (2026-12-14: 50 GitMirrorBehind alerts,
    one per mirrored repository, were 50 tickets for two causes): the
    workload's (namespace and `workload_of`) when an alert names one, else its
    name's and namespace's. The group fires while any of its alerts in the
    payload fires, from the start of their latest spell, and is resolved when
    all of them are. Its `alertname` is its first alert by severity, then by
    name; `alerts` names them all when there are more."""
    if not isinstance(data, dict) or data.get("version") != "4" or not isinstance(data.get("alerts"), list):
        return None, 0
    groups: dict = {}
    skipped = 0
    for alert in data["alerts"][:most]:
        labels = alert.get("labels") if isinstance(alert, dict) else None
        status = alert.get("status") if isinstance(alert, dict) else None
        fingerprint = alert.get("fingerprint") if isinstance(alert, dict) else None
        name = labels.get("alertname") if isinstance(labels, dict) else None
        started = _when(alert.get("startsAt")) if isinstance(alert, dict) else None
        if (status not in STATES or not isinstance(fingerprint, str) or not _FINGERPRINT_RE.fullmatch(fingerprint)
                or not isinstance(name, str) or not _ALERTNAME_RE.fullmatch(name) or started is None):
            skipped += 1
            continue
        kind, workload, own = workload_of(labels, name, now)
        raw_namespace, company = _label(labels, "namespace"), _label(labels, "company") or _label(labels, "business")
        # An Argo CD app's own namespace (its `dest_namespace`) is where it runs: another company's app is theirs.
        namespace = own or raw_namespace
        if any(other == company or (other and (other in namespace or other in raw_namespace)) for other in others) \
                or skipped_namespace(namespace, skip) or skipped_namespace(raw_namespace, skip):
            skipped += 1
            continue
        kind_label = labels.get("kind")
        # A workload's group is told one alert name at a time (its own event, its own facts and severity),
        # all under the workload's subject: one ticket, each name resolved on its own.
        # An Argo CD app is one whatever namespace an alert gives it (only some carry `dest_namespace`).
        group = (("workload", "" if kind == "app" else namespace, kind, workload, name) if workload else ("alert", name, namespace))
        groups.setdefault(group, []).append({
            "namespace": namespace,
            "name": name, "status": status, "started": started, "ended": _when(alert.get("endsAt")) if status == "resolved" else None,
            "severity": _label(labels, "severity"), "repo": _label(labels, "repo"), "company": company,
            "kind": kind_label if isinstance(kind_label, str) and KIND_VALUE_RE.fullmatch(kind_label) else ""})
    # A payload cut short (the receiver's maxAlerts) may show only resolved alerts
    # of a group that still fires: its own status, counted before the cut, says so.
    cut_while_firing = data.get("status") == "firing" and isinstance(data.get("truncatedAlerts"), int) and data["truncatedAlerts"] > 0
    items = []
    for group, alerts in groups.items():
        firing = [a for a in alerts if a["status"] == "firing"]
        if not firing and cut_while_firing:
            continue
        # The newest spell's alerts alone tell its severity and name (an old failure still firing is not news).
        these = firing or alerts
        began = spell_start([a["started"] for a in these])
        items.append(_group_item(group, [a for a in these if a["started"] >= began], now))
    skipped += max(0, len(data["alerts"]) - most)
    return items, skipped


def alerts_now(series: list, now: float) -> dict:
    """Prometheus's firing alerts (`ALERTS{alertstate="firing"}`, as broker.py `shape_series` gives them:
    [{"labels", "value"}]) as an Alertmanager webhook of them (version 4), for `alert_items`. Prometheus
    says what fires, not since when: each is told as firing from now (a spell of its own, as a group
    that fires again after its ticket closed is), and its fingerprint is its labels'."""
    alerts = []
    for one in series if isinstance(series, list) else []:
        labels = {k: v for k, v in (one.get("labels") or {}).items() if k != "alertstate"} if isinstance(one, dict) else {}
        if not labels.get("alertname"):
            continue
        said = json.dumps(sorted(labels.items()), separators=(",", ":"))
        alerts.append({"status": "firing", "labels": labels, "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                       "endsAt": "0001-01-01T00:00:00Z", "fingerprint": hashlib.sha256(said.encode("utf-8")).hexdigest()[:16]})
    return {"version": "4", "status": "firing", "alerts": alerts}


# How long a broker that just started waits to read what fires before it goes on with its saved state alone.
AT_START_GIVE_UP_SECONDS = 15 * 60
AT_START_RETRY_SECONDS = 60
AT_START_QUERY = 'ALERTS{alertstate="firing"}'
AT_START_MAX_ALERTS = 300           # as many as the read gives (broker.py MAX_OBSERVE_SERIES); at so many, some may be missing


class AlertsAtStart:
    """A broker that just started knows within a minute what fires (docs/events.md, "Lab alerts"):
    it asks Prometheus once for its firing alerts (the ones Alertmanager is sent) and, for each
    business's lab-alerts source, opens again every filed ticket whose group fires though it was
    closed meanwhile, sees the open ones firing, and has the watch look at one that neither fires now
    nor was seen firing for a day (`Router.silent_at_start`: its resolve never came). Until then the tick hears that whether its
    alert tickets fire is not known (eventtickets.py `awaiting`), and waits for the next tick. A
    read that fails is tried again each minute; past AT_START_GIVE_UP_SECONDS the saved state
    stands, said once as a finding, so a broken read never stops alert work. `read()` gives the
    series or None."""

    def __init__(self, alerts: "LabAlerts", tickets, read, log, clock=time.time, sleep=time.sleep):
        self.alerts, self.tickets, self.read, self.log, self.clock, self.sleep = alerts, tickets, read, log, clock, sleep

    def businesses(self) -> list:
        return [b for b in self.alerts.businesses if self.alerts.source(b) is not None]

    def once(self) -> bool:
        """One read and what it opens again; False when Prometheus did not answer."""
        series = self.read()
        if series is None:
            return False
        now = self.clock()
        router = self.alerts.router() if callable(self.alerts.router) else self.alerts.router
        for business in self.businesses():
            source = self.alerts.source(business)
            items, _skipped = alert_items(alerts_now(series, now), now, tuple(b for b in self.alerts.businesses if b != business), source.skip_namespaces, AT_START_MAX_ALERTS)
            counts: dict = {}
            for item in items or []:
                event, facts = store_event(source, item)
                if event is None or router is None:
                    continue
                word = router.reopen_firing(business, source, event["payload"], facts) or "left"
                counts[word] = counts.get(word, 0) + 1
            # Only a whole list says what does not fire: none left out past the most it holds, and never an empty one
            # (the lab's Watchdog alert always fires, so an empty answer is a Prometheus that just started).
            if items and router is not None and len(series) < AT_START_MAX_ALERTS:
                silent = router.silent_at_start(business, source, {item["subject"] for item in items})
                if silent:
                    counts["silent"] = silent
            self.tickets.known(business)
            self.log(time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), event="alerts_at_start", result="read", business=business,
                     firing=len(items or []), **counts)
        return True

    def run(self) -> None:
        began = self.clock()
        while not self.once():
            if self.clock() - began >= AT_START_GIVE_UP_SECONDS:
                for business in self.businesses():
                    self.tickets.known(business)
                self.log(time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), event="alerts_at_start", result="unreachable",
                         finding=True, minutes=int((self.clock() - began) // 60), reason="Prometheus did not answer; the saved state stands")
                return
            self.sleep(AT_START_RETRY_SECONDS)

    def start(self) -> threading.Thread:
        self.tickets.awaiting(self.businesses())
        thread = threading.Thread(target=self.run, name="alerts-at-start", daemon=True)
        thread.start()
        return thread


class LabAlerts:
    """What the webhook port does with `/v1/alertmanager/<business>`.
    `config` is the event registry (relay.EventsConfig) or None, `router`
    a callable giving the broker's event router (set after the port starts),
    `businesses` every business of this broker."""

    def __init__(self, broker, config, router, key_dir: str, businesses: tuple, log, clock=time.time, append_events=append):
        self.broker, self.config, self.router, self.key_dir = broker, config, router, key_dir
        self.businesses, self.log, self.clock, self.append = tuple(businesses), log, clock, append_events

    def source(self, business: str):
        sources = (self.config.businesses.get(business) or {}) if self.config is not None else {}
        return next((s for _n, s in sorted(sources.items()) if s.kind in LAB_KINDS and s.on), None)

    def token(self, business: str) -> str | None:
        if not self.key_dir:
            return None
        try:
            with open(os.path.join(self.key_dir, business, TOKEN_FILE), "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _TOKEN_RE.fullmatch(value) else None

    def _audit(self, remote: str, decision: str, reason: str, **more) -> None:
        self.log(time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), event="lab_alerts", decision=decision, reason=reason,
                 remote=remote, **more)

    def handle(self, method: str, business: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if method != "POST":
            return NOT_ALLOWED
        source = self.source(business)
        if source is None:
            self._audit(remote, "refused", "no_alert_source", business=business if business in self.businesses else None)
            return NOT_FOUND
        token = self.token(business)
        if token is not None:
            given = (headers.get("authorization") or "").strip()
            if not hmac.compare_digest(given.encode("utf-8", "replace"), f"Bearer {token}".encode("ascii")):
                self._audit(remote, "refused", "bad_token", business=business)
                return FORBIDDEN
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
        items, skipped = alert_items(data, self.clock(), tuple(b for b in self.businesses if b != business), source.skip_namespaces)
        if items is None:
            self._audit(remote, "refused", "not_version_4", business=business, bytes=len(body))
            return BAD
        router = self.router() if callable(self.router) else self.router
        events, meta = [], []
        for item in items:
            event, facts = store_event(source, item)
            if event is None:
                skipped += 1
                continue
            events.append(event)
            meta.append((event["payload"], facts))
        if not events:
            self._audit(remote, "ignored", "no_alerts", business=business, skipped=skipped)
            return OK
        receipts = self.append(self.broker, business, events)
        if receipts is None:
            self._audit(remote, "deferred", "store_away", business=business, alerts=len(events))
            return AWAY
        routed = 0
        for (payload, facts), receipt in zip(meta, receipts):
            word = receipt.get("status") if isinstance(receipt, dict) else None
            if word == "appended" and router is not None:
                router.route(business, source, payload["type"], facts, payload)
                routed += 1
            elif word == "duplicate" and router is not None and callable(getattr(router, "still_firing", None)):
                # Alertmanager's repeat of a group that still fires: nothing is routed again, but its
                # ticket is seen firing (relay.py `Router.alert_watch`).
                router.still_firing(business, source, payload)
        self._audit(remote, "taken", "ok", business=business, alerts=len(events), routed=routed, skipped=skipped)
        return OK
