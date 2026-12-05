"""The event bus's alerting policies, wired by the system (docs/events.md,
"What the system sets up"; the related change).

The Pub/Sub plumbing is infrastructure, and for a company whose project the
lab manages (`managed: lab`) its infrastructure as code is its file in the
lab's repository, `gcp/<company>.json`: `bromigos connect gcloud` makes what
`roles.events` declares there (each source's topic and subscription, the
sender's publish right, the identity's subscribe right, and a Pub/Sub
notification channel for an alert topic), with the same one sign-in that
sets up the identity. The identity itself is never given anything that
creates or grants (connect refuses such permissions by rule).

What changes all the time is the alerting policies: people add them. So a
held source whose registry entry says `setup: true` is checked by the broker
at start and every hour, through the company's own identity, with what it
already holds (`roles/monitoring.viewer`, `roles/pubsub.viewer`, and the
custom role's `monitoring.alertPolicies.update`):

  * its topic and subscription exist (else it says connect still has to make
    them, and checks again in an hour);
  * for a `pubsub` source: the notification channel to its topic exists, and
    every enabled alerting policy carries it (its other channels stay), and
    each policy without a `kind` user label gets one from what its
    conditions watch (KINDS). A label a person set is never changed; a policy
    labelled `events: off` is left alone; `flapping` is never inferred.

A company with its own infrastructure as code (`managed: external`, like
EXAMPLECO) wires its policies there, and the broker leaves its project alone.
Every step is one log line (`event_setup`) with fixed words and short names.
Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["EventSetup", "classify", "KINDS", "PERMISSIONS"]

PUBSUB = "https://pubsub.googleapis.com/v1"
MONITORING = "https://monitoring.googleapis.com/v3"
HOSTS = ("pubsub.googleapis.com", "monitoring.googleapis.com")
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
EVERY_SECONDS = 3600
MAX_POLICIES = 500
# What it uses of what the identity already holds; nothing that creates or grants.
PERMISSIONS = ("pubsub.topics.get", "pubsub.subscriptions.get", "monitoring.notificationChannels.list", "monitoring.alertPolicies.list",
               "monitoring.alertPolicies.update")
# A policy's kind, from what its conditions watch (their filters, queries and
# names, and the policy's own name), first match wins. Money first: it is never
# acted on, so a doubtful policy errs toward told-only.
KINDS = (
    ("money", re.compile(r"billing|budget|\bcredits?\b|balance|quota|spend", re.I)),
    ("job-failed", re.compile(r"run\.googleapis\.com/job/completed_(execution|task)_count|cloud_run_job", re.I)),
    ("scheduler-failed", re.compile(r"cloudscheduler|cloud_scheduler_job", re.I)),
    ("crashloop", re.compile(r"restart_count|crash|CrashLoopBackOff", re.I)),
    ("bad-deploy", re.compile(r"run\.googleapis\.com/request_(count|latencies)|5xx", re.I)),
)
_NAME_RE = re.compile(r"projects/([a-z][a-z0-9-]{4,28}[a-z0-9])/(topics|subscriptions)/([A-Za-z][A-Za-z0-9._~%+-]{2,254})")
_POLICY_RE = re.compile(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/alertPolicies/[0-9]{1,30}")
_CHANNEL_RE = re.compile(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/notificationChannels/[0-9]{1,30}")


class SetupError(Exception):
    def __init__(self, step: str, why: str):
        super().__init__(f"{step}: {why}")
        self.step, self.why = step, why


class Waiting(Exception):
    """Something connect gcloud makes is not there yet."""


def classify(policy: dict) -> str:
    """A policy's kind from what its conditions watch, or ''."""
    texts = [str(policy.get("displayName") or "")]
    for condition in policy.get("conditions") or []:
        if not isinstance(condition, dict):
            continue
        texts.append(str(condition.get("displayName") or ""))
        for key in ("conditionThreshold", "conditionAbsent", "conditionMatchedLog", "conditionMonitoringQueryLanguage",
                    "conditionPrometheusQueryLanguage", "conditionSql"):
            part = condition.get(key)
            if isinstance(part, dict):
                texts += [str(part.get(field) or "") for field in ("filter", "query")]
    text = "\n".join(texts)
    return next((kind for kind, pattern in KINDS if pattern.search(text)), "")


def _http(method: str, url: str, headers: dict, body, timeout: float) -> tuple:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS:
        raise OSError("host_not_allowed")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(4 << 20)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read(1 << 20)
    except (urllib.error.URLError, ValueError, TimeoutError) as error:
        raise OSError(type(error).__name__) from None


class EventSetup:
    """Checks each `setup: true` source of a lab-managed company and wires
    its alerting policies (the module's docstring). `site_of(business)` is
    gcp's desk's `site`, `token` gcp.access_token."""

    def __init__(self, broker, config, site_of, token, http=_http, clock=time.time):
        self.broker, self.config, self.site_of, self.token, self.http, self.clock = broker, config, site_of, token, http, clock
        self.stop = threading.Event()

    def log(self, **fields) -> None:
        self.broker.log(event="event_setup", **fields)

    def _call(self, business: str, method: str, url: str, body=None) -> tuple:
        headers = {"Authorization": f"Bearer {self.token(business, (SCOPE,))}", "Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        status, raw = self.http(method, url, headers, data, 30.0)
        try:
            answer = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def sources(self) -> list:
        return [(b, s) for b, sources in sorted(self.config.businesses.items()) for _n, s in sorted(sources.items())
                if getattr(s, "setup", False) and s.on]

    def run_once(self) -> dict:
        """Every `setup` source, once: {"<business>/<source>": "done" | "waiting: why" | "skipped: why" | "failed: why"}."""
        out = {}
        for business, source in self.sources():
            where = f"{business}/{source.name}"
            try:
                out[where] = self.reconcile(business, source)
            except Waiting as waiting:
                out[where] = f"waiting: {waiting}"
                self.log(result="waiting", business=business, source=source.name, reason=str(waiting)[:120])
            except SetupError as error:
                out[where] = f"failed: {error.step}: {error.why}"
                self.log(result="failed", business=business, source=source.name, step=error.step, reason=error.why[:120])
            except Exception as error:  # noqa: BLE001 - one source that broke never stops the others; the next hour tries again
                reason = str(getattr(error, "reason", "") or type(error).__name__)[:60]
                out[where] = f"failed: {reason}"
                self.log(result="failed", business=business, source=source.name, reason=reason)
        return out

    def reconcile(self, business: str, source) -> str:
        site = self.site_of(business)
        if getattr(site, "managed", "lab") != "lab":
            self.log(result="skipped", business=business, source=source.name, reason="managed_externally")
            return "skipped: the company's own infrastructure as code wires these"
        topic, subscription = _NAME_RE.fullmatch(source.topic or ""), _NAME_RE.fullmatch(source.subscription or "")
        if topic is None or subscription is None or topic.group(2) != "topics" or subscription.group(2) != "subscriptions":
            raise SetupError("names", "a setup source names its topic and subscription")
        if topic.group(1) != site.project or subscription.group(1) != site.project:
            raise SetupError("names", f"the topic and subscription are the company's own project's ({site.project})")
        for what, name in (("topic", source.topic), ("subscription", source.subscription)):
            status, _answer = self._call(business, "GET", f"{PUBSUB}/{name}")
            if status == 404:
                raise Waiting(f"the {what} is not made yet: the owner's `bromigos connect gcloud` makes it from gcp/{business}.json roles.events")
            if status != 200:
                raise SetupError(what, f"Google answered {status} reading it")
        made = self._policies(business, site, source) if source.kind == "pubsub" else []
        self.log(result="done", business=business, source=source.name, made=made)
        return "done"

    def _channel(self, business: str, site, source) -> str:
        url = f"{MONITORING}/projects/{site.project}/notificationChannels?" + urllib.parse.urlencode({"filter": 'type="pubsub"', "pageSize": "100"})
        status, answer = self._call(business, "GET", url)
        if status != 200:
            raise SetupError("channel", f"Google answered {status} listing the notification channels")
        for channel in answer.get("notificationChannels") or []:
            if isinstance(channel, dict) and (channel.get("labels") or {}).get("topic") == source.topic and _CHANNEL_RE.fullmatch(str(channel.get("name"))):
                return channel["name"]
        raise Waiting(f"no Pub/Sub notification channel to the topic yet: the owner's `bromigos connect gcloud` makes it from gcp/{business}.json "
                      "roles.events")

    def _policies(self, business: str, site, source) -> list:
        channel = self._channel(business, site, source)
        url = f"{MONITORING}/projects/{site.project}/alertPolicies"
        policies, token = [], ""
        while len(policies) < MAX_POLICIES:
            status, answer = self._call(business, "GET", url + "?" + urllib.parse.urlencode({"pageSize": "100", **({"pageToken": token} if token else {})}))
            if status != 200:
                raise SetupError("policies", f"Google answered {status} listing the alerting policies")
            policies += [p for p in answer.get("alertPolicies") or [] if isinstance(p, dict)]
            token = answer.get("nextPageToken") or ""
            if not token:
                break
        attached = labelled = 0
        for policy in policies:
            name = str(policy.get("name") or "")
            labels = dict(policy.get("userLabels") or {})
            if not _POLICY_RE.fullmatch(name) or policy.get("enabled") is False or labels.get("events") == "off":
                continue
            channels = list(policy.get("notificationChannels") or [])
            change, mask = {}, []
            if channel not in channels:
                change["notificationChannels"] = channels + [channel]
                mask.append("notificationChannels")
            if "kind" not in labels:
                kind = classify(policy)
                if kind:
                    change["userLabels"] = {**labels, "kind": kind}
                    mask.append("userLabels")
            if not mask:
                continue
            status, _answer = self._call(business, "PATCH", f"{MONITORING}/{name}?" + urllib.parse.urlencode({"updateMask": ",".join(mask)}), change)
            if status != 200:
                self.log(result="failed", business=business, source=source.name, step="policy", policy=name.rsplit("/", 1)[-1], status=status)
                continue
            attached += "notificationChannels" in mask
            labelled += "userLabels" in mask
        return ([f"channel on {attached} policies"] if attached else []) + ([f"kind on {labelled} policies"] if labelled else [])

    def watch(self) -> None:
        while True:
            self.run_once()
            if self.stop.wait(EVERY_SECONDS):
                return

    def start(self) -> threading.Thread | None:
        if not self.sources():
            return None
        thread = threading.Thread(target=self.watch, name="event-setup", daemon=True)
        thread.start()
        return thread
