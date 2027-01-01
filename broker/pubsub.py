"""The event bus's sources held open by the lab (docs/events.md, "Pub/Sub"):
one puller per Pub/Sub subscription the registry names.

  * **The pull.** `POST https://pubsub.googleapis.com/v1/<subscription>:pull`
    (`maxMessages` 100), held as long as Pub/Sub holds it, again at once
    after messages, with backoff on errors (1, 2, 5, 10, 30, 60 s). The
    identity is the company's own cloud identity (ticket 483, gcp.py), with
    `roles/pubsub.subscriber` on the named subscriptions only: never a
    founder's. Without it the puller says "held: no cloud identity" and pulls
    nothing.
  * **Written down, then acknowledged.** Each message becomes an event
    (relay.py `store_event`: the kind's allowed facts, nothing that looks
    like an address or a credential), appended to the session store, routed
    when the store says `appended`, and only then acknowledged
    (`:acknowledge`). A message the store did not take is not acknowledged,
    so Pub/Sub delivers it again after its ack deadline; the subscription
    keeps seven days. A message that is not an event (a shape this kind
    does not know) is acknowledged with one log line: one bad message never
    blocks the rest.

Two kinds:

  * `pubsub`: Cloud Monitoring's notifications (`{"incident": {...},
    "version": "1.2"}`), type `incident.opened` or `incident.closed`,
    subject `incident/<incident id>`, delivery the message id; facts from
    the incident's fields and the message's attributes, by the kind's
    allowlist (the policy's name, the incident id, opened or closed, the
    resource type, the project, the severity, `kind` from the policy's user
    labels or the attributes, and `repo` from the registry's map). Billing
    budgets' notifications (`budgetDisplayName`) are `budget.notified`,
    `kind: money`, `alert: budget`, provider `google-cloud` and the
    threshold the spend passed. A `kind: money` policy with an `alert`
    label (balance, quota or budget) is a provider's alert: its `provider`,
    `product` and `threshold` labels ride along, for the founders' fixed
    words.
  * `gmail`: the agents' mailbox's `users.watch` publishes `{emailAddress,
    historyId}` to a topic; the puller renews the watch daily (the mailbox's
    own Google sign-in, google_desk.py), reads the mailbox's history since
    its own cursor (never the mail keeper's) and makes one `mail.received`
    per new message: subject `mail/<thread id>`, delivery the message id,
    facts only the sender's domain and a kind the broker classifies from
    the sender and the subject, read and dropped (`classify`): cloud-alert,
    vendor-notice, billing, legal or other. Customers' mail (the founders'
    marking) carries no domain. A cloud alert by mail is routed by the
    `alerts_as` source's rules, as if it had come through Pub/Sub; billing
    mail is money (`money`, `brief`) and legal mail `brief`, whatever the
    rules say: never an act. Every mail event wakes the mail keeper. The
    body is never in the event: the acting ghost reads the mail again
    through the mail desk's route (mail_desk.py).

Every decision is one log line (`event_pubsub`) with fixed words, the
source, type and delivery: never a body, a subject, an address or a token.
Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time

import gcp  # beside this file: the company's cloud identity
from directacts import targets_of  # beside this file
from relay import FACTS, INFORM_ACTIONS, PROVIDER_ALERTS, WAITS, Rule, Source, _http, _iso, acted_event, append, store_event

__all__ = ["PubSubPuller", "classify", "incident_item", "mail_item", "provider_facts", "SCOPE", "PULL_MAX", "WATCH_EVERY_SECONDS"]

PUBSUB = "https://pubsub.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/pubsub"
PULL_MAX = 100
PULL_SECONDS = 90
MAX_ANSWER_BYTES = 10 << 20
WATCH_EVERY_SECONDS = 86400       # Gmail's watch lasts seven days; renewed daily
HELD_WAIT_SECONDS = 600
MAX_MAIL_PER_NOTICE = 50
MAIL_CURSORS_NAME = "event_mail_cursors.json"
# A backlog of incidents is not work (2026-12-03: NORTHWIND's subscription, first
# pulled, held 25 old openings): an incident.opened is worked only while it is
# open. One opened longer than this before the lab first saw it, one whose
# close came in the same pull or earlier, or one Cloud Monitoring says is
# closed now is skipped: recorded, never routed, and counted in one line.
STALE_SECONDS = 24 * 3600
MONITORING = "https://monitoring.googleapis.com/v3"
MONITORING_SCOPE = "https://www.googleapis.com/auth/monitoring.read"
MAX_CLOSED_KEPT = 2000
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
_MESSAGE_ID_RE = re.compile(r"[0-9a-f]{8,32}")
_HISTORY_RE = re.compile(r"[0-9]{1,20}")
_LABEL_ID_RE = re.compile(r"[A-Za-z0-9_]{1,100}")
_DOMAIN_RE = re.compile(r"[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})+")
_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
_SKIP_LABELS = {"DRAFT", "SENT", "SPAM", "TRASH", "CHAT"}

# ---------------------------------------------------------------- the mail's kind

# Money first (it is never acted on), then legal, then alerts: a mail that
# reads as both an alert and a bill is a bill.
_BILLING = re.compile(r"\b(bill(ing)?|invoice|receipt|payment|paid|charge[ds]?|refund|credits?|budget|quota|plan limit|subscription|renewal|"
                      r"overdue|past due|purchase|order|balance|top.?up|spend(ing)?|cost)\b", re.I)
_BILLING_SENDERS = ("payments-noreply@google.com", "billing-noreply@google.com", "googlecloud-billing@google.com")
_BILLING_DOMAINS = ("stripe.com", "paypal.com", "billing.google.com")
_LEGAL = re.compile(r"\b(legal|terms of (service|use)|privacy policy|dmca|subpoena|trademark|copyright|lawsuit|litigation|attorney|counsel|"
                    r"cease and desist|gdpr|data processing (agreement|addendum)|contract|agreement)\b", re.I)
_ALERT_SENDERS = ("alerting-noreply@google.com", "monitoring-noreply@google.com", "noreply-monitoring@google.com")
_ALERT = re.compile(r"\b(incident|alert(ing)?|uptime check|is (down|failing)|error rate|crash(ed|ing)?|outage)\b", re.I)
_VENDOR = re.compile(r"^(no-?reply|do-?not-?reply|notifications?|notify|alerts?|updates?|support|team|hello|info|news|service)([+._-].*)?@", re.I)


def classify(sender: str, subject: str) -> str:
    """The mail's kind (relay.MAIL_KINDS) from its sender's address and its
    subject, both read here and dropped: billing, legal, cloud-alert,
    vendor-notice or other."""
    sender = (sender or "").lower()
    domain = sender.rpartition("@")[2]
    subject = subject or ""
    if sender in _BILLING_SENDERS or any(domain == d or domain.endswith("." + d) for d in _BILLING_DOMAINS) or _BILLING.search(subject):
        return "billing"
    if _LEGAL.search(subject):
        return "legal"
    if sender in _ALERT_SENDERS or (domain in ("google.com", "cloud.google.com") and _ALERT.search(subject)):
        return "cloud-alert"
    if _VENDOR.match(sender):
        return "vendor-notice"
    return "other"


# ---------------------------------------------------------------- one message, one event

def _parse_iso(value):
    """Seconds since the epoch of an ISO time the item carries, or None."""
    from datetime import datetime, timezone
    if not isinstance(value, str) or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z", value):
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _data(message: dict):
    raw = message.get("data")
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4), validate=False).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None


def _when(value, fallback: str) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 1e9 < value < 1e11:
        return _iso(float(value))
    if isinstance(value, str) and re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}.*", value):
        return value[:19] + "Z"
    return fallback


def incident_item(source: Source, message: dict) -> dict | None:
    """The event (relay's item shape, before `store_event`) of one Pub/Sub
    message of Cloud Monitoring's or a billing budget's, or None when it is
    neither."""
    delivery = message.get("messageId")
    if not isinstance(delivery, str):
        return None
    published = _when(message.get("publishTime"), "")
    attributes = message.get("attributes") if isinstance(message.get("attributes"), dict) else {}
    facts = {k: v for k, v in attributes.items() if k in FACTS["pubsub"] and isinstance(v, str)}
    data = _data(message)
    if isinstance(data, dict) and isinstance(data.get("incident"), dict):
        incident = data["incident"]
        state = str(incident.get("state") or "").lower()
        kind = {"open": "incident.opened", "closed": "incident.closed"}.get(state)
        incident_id = incident.get("incident_id")
        if kind is None or not isinstance(incident_id, str):
            return None
        resource = incident.get("resource") if isinstance(incident.get("resource"), dict) else {}
        labels = incident.get("policy_user_labels") if isinstance(incident.get("policy_user_labels"), dict) else {}
        found = {"policy": incident.get("policy_name"), "incident": incident_id, "state": "opened" if state == "open" else "closed",
                 "resource": resource.get("type"), "project": incident.get("scoping_project_id") or (resource.get("labels") or {}).get("project_id"),
                 "severity": str(incident.get("severity") or "").lower() or None,
                 # The policy's own label first; else the registry's exact names (`facts.kind`).
                 "kind": labels.get("kind") or source.kind_for(str(incident.get("policy_name") or ""))}
        facts.update({k: v for k, v in found.items() if isinstance(v, str) and v})
        money = provider_facts(labels, facts.get("kind"))
        if money:
            # A provider's money alert: what the founders' words need, in place of the resource and severity.
            for name in ("resource", "severity", "project"):
                facts.pop(name, None)
            facts.update(money)
        at = _when(incident.get("ended_at") if state == "closed" else incident.get("started_at"), published)
        subject = f"incident/{incident_id}"
        targets = targets_of(incident)
    elif isinstance(data, dict) and isinstance(data.get("budgetDisplayName"), str):
        kind, at, targets = "budget.notified", published, {}
        facts.update({"policy": data["budgetDisplayName"], "kind": "money", "alert": "budget", "provider": "google-cloud"})
        # The threshold the spend (or the forecast) passed, as a whole percent; none when the notice crossed none.
        crossed = data.get("alertThresholdExceeded", data.get("forecastThresholdExceeded"))
        if isinstance(crossed, (int, float)) and not isinstance(crossed, bool) and 0 < crossed <= 10:
            facts["threshold"] = str(int(round(crossed * 100)))
        budget = attributes.get("budgetId") if isinstance(attributes.get("budgetId"), str) else ""
        subject = f"budget/{budget}" if re.fullmatch(r"[A-Za-z0-9._-]{1,100}", budget) else f"budget/{delivery}"
    else:
        return None
    if facts.get("policy") and not facts.get("repo"):
        repo = source.repo_for(facts)
        if repo:
            facts["repo"] = repo
    # `targets`: what a direct act may name (directacts.py); never stored.
    return {"source": source.name, "type": kind, "subject": subject, "delivery": delivery, "at": at or published, "facts": facts, "targets": targets}


_LABEL_VALUE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")


def provider_facts(labels: dict, kind) -> dict:
    """A money policy's provider alert, from its user labels:
    `alert` (balance, quota or budget), `provider` (`google-cloud` when it
    names none), `product` and `threshold` (a whole percent). {} for any
    other incident: only `kind: money` policies with an `alert` label are."""
    alert = labels.get("alert") if isinstance(labels, dict) else None
    if kind != "money" or alert not in PROVIDER_ALERTS:
        return {}
    out = {"alert": alert, "provider": "google-cloud"}
    for name in ("provider", "product"):
        value = labels.get(name)
        if isinstance(value, str) and _LABEL_VALUE_RE.fullmatch(value):
            out[name] = value
    threshold = labels.get("threshold")
    if isinstance(threshold, str) and re.fullmatch(r"[1-9][0-9]{0,2}", threshold):
        out["threshold"] = threshold
    return out


# Google Workspace Events' Meet events (developers.google.com/workspace/events/
# guides/events-meet), as the bus's types: the CloudEvents type in the
# message's `ce-type` attribute, the resource's name in its data. The
# subscription's own lifecycle events renew it at once.
MEET_TYPES = {"google.workspace.meet.conference.v2.ended": ("call.ended", "ended"),
              "google.workspace.meet.transcript.v2.fileGenerated": ("call.transcript_ready", "transcript"),
              "google.workspace.meet.smartNote.v2.fileGenerated": ("call.notes_ready", "notes"),
              "google.workspace.events.subscription.v1.expirationReminder": ("subscription.expiring", "expiring"),
              "google.workspace.events.subscription.v1.expired": ("subscription.expired", "expired"),
              "google.workspace.events.subscription.v1.suspended": ("subscription.suspended", "suspended")}
MEET_EVENT_TYPES = ("google.workspace.meet.conference.v2.ended", "google.workspace.meet.transcript.v2.fileGenerated",
                    "google.workspace.meet.smartNote.v2.fileGenerated")
WORKSPACE_EVENTS = "https://workspaceevents.googleapis.com/v1"
USERINFO = "https://www.googleapis.com/oauth2/v3/userinfo"
MEET_SCOPE = "https://www.googleapis.com/auth/meetings.space.readonly"
MEET_SUBSCRIPTIONS_NAME = "meet_subscriptions.json"
_RECORD_IN_RE = re.compile(r"conferenceRecords/([A-Za-z0-9_-]{1,200})")
_SUBSCRIPTION_NAME_RE = re.compile(r"subscriptions/[A-Za-z0-9_-]{1,200}")
_SUB_RE = re.compile(r"[0-9]{5,40}")


def meet_item(source: Source, message: dict) -> dict | None:
    """The event of one Workspace Events message of Meet's (or of the
    subscription's own), or None when it is neither. The subject is the
    call (`call/<conference record id>`) or the subscription; the facts the
    kind and the account, never a word of the call."""
    delivery = message.get("messageId")
    attributes = message.get("attributes") if isinstance(message.get("attributes"), dict) else {}
    found = MEET_TYPES.get(attributes.get("ce-type"))
    if not isinstance(delivery, str) or found is None:
        return None
    kind, word = found
    data = _data(message)
    names = [v.get("name") for v in data.values() if isinstance(v, dict)] if isinstance(data, dict) else []
    record = next((m.group(1) for m in (_RECORD_IN_RE.match(n) for n in names if isinstance(n, str)) if m), None)
    if kind.startswith("call.") and record is None:
        return None
    published = _when(message.get("publishTime"), "")
    return {"source": source.name, "type": kind, "subject": f"call/{record}" if record else f"subscription/{source.name}", "delivery": delivery,
            "at": _when(attributes.get("ce-time"), published) or published, "facts": {"kind": word, "account": source.mailbox or "default"}}


def mail_item(source: Source, message_id: str, thread_id: str, at: str, domain: str, kind: str) -> dict:
    facts = {"kind": kind}
    if domain:
        facts["domain"] = domain
        repo = source.repo_for(facts) if kind == "vendor-notice" else ""
        if repo:
            facts["repo"] = repo
    return {"source": source.name, "type": "mail.received", "subject": f"mail/{thread_id or message_id}", "delivery": message_id, "at": at, "facts": facts}


# ---------------------------------------------------------------- the puller

class PubSubPuller:
    """One subscription's pull for one business (the module's docstring).
    `tokens` is gcp.access_token; `mail` the broker's mail desk (gmail)."""

    def __init__(self, broker, business: str, source: Source, router, sources: dict | None = None, tokens=None, http=_http, clock=time.time,
                 sleep=None, state_dir: str = ""):
        self.broker, self.business, self.source, self.router = broker, business, source, router
        self.sources = sources or {source.name: source}
        self.tokens = tokens or gcp.access_token
        self.http, self.clock, self.state_dir = http, clock, state_dir
        self.stop = threading.Event()
        self._sleep = sleep or self.stop.wait
        self.last_watch = None
        self.cursor = self._read_cursor()
        # Incidents whose close this puller has seen (subject -> when), for `stale`.
        self.closed_seen: dict = {}

    def log(self, **fields) -> None:
        self.broker.log(time=_iso(self.clock()), event="event_pubsub", business=self.business, source=self.source.name, **fields)

    # ---- Pub/Sub

    def _token(self) -> str | None:
        try:
            return self.tokens(self.business, (SCOPE,))
        except gcp.GcpUnavailable as error:
            self._held_why = str(getattr(error, "reason", "") or "unavailable")[:60]
            return None

    def _call(self, token: str, verb: str, body: dict) -> tuple:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        return self.http("POST", f"{PUBSUB}/{self.source.subscription}:{verb}", headers, json.dumps(body).encode("ascii"), PULL_SECONDS, MAX_ANSWER_BYTES)

    def once(self) -> str:
        """One pull, followed through. Returns why it ended, in fixed words:
        `pulled`, `quiet`, `held` (no cloud identity), `no_mailbox`,
        `refused`, `status`, `broken`, `not_json`, `store_away`."""
        if self.source.kind == "gmail" and not self._mailbox_ready():
            return "no_mailbox"
        if self.source.kind == "meet" and not self._meet_ready():
            return "no_mailbox"
        token = self._token()
        if token is None:
            return "held"
        if self.source.kind == "gmail":
            self.watch_if_due()
        if self.source.kind == "meet":
            self.subscribe_if_due()
        try:
            status, raw = self._call(token, "pull", {"maxMessages": PULL_MAX})
        except OSError:
            return "broken"
        if status in (401, 403, 404):
            return "refused"
        if status != 200:
            return "status"
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            return "not_json"
        received = data.get("receivedMessages", []) if isinstance(data, dict) else None
        if not isinstance(received, list):
            return "not_json"
        if not received:
            return "quiet"
        batch, meta, done, mail_cursor = [], [], [], None
        for entry in received[:PULL_MAX]:
            ack = entry.get("ackId") if isinstance(entry, dict) else None
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(ack, str) or not isinstance(message, dict):
                continue
            if self.source.kind == "gmail":
                items, mail_cursor, ok = self._mail_items(message, mail_cursor)
                if not ok:
                    continue          # not acknowledged: Pub/Sub delivers it again
            elif self.source.kind == "meet":
                item = meet_item(self.source, message)
                items = [item] if item is not None else []
                if item is None:
                    self.log(result="refused", reason="not_a_meet_event", delivery=str(message.get("messageId"))[:40])
            else:
                item = incident_item(self.source, message)
                items = [item] if item is not None else []
                if item is None:
                    self.log(result="refused", reason="not_an_incident", delivery=str(message.get("messageId"))[:40])
            first = len(batch)
            for item in items:
                event, facts = store_event(self.source, item)
                if event is None:
                    self.log(result="refused", reason=facts, delivery=str(item.get("delivery"))[:40])
                    continue
                batch.append(event)
                meta.append((event["payload"], facts, item.get("targets") or {}))
            done.append((ack, first, len(batch)))
        receipts = append(self.broker, self.business, batch) if batch else []
        if receipts is None:
            return "store_away"
        now = self.clock()
        for payload, _facts, _targets in meta:
            if payload["type"] == "incident.closed":
                self.closed_seen[payload["subject"]] = now
        if len(self.closed_seen) > MAX_CLOSED_KEPT:
            for subject in sorted(self.closed_seen, key=self.closed_seen.get)[: len(self.closed_seen) - MAX_CLOSED_KEPT]:
                del self.closed_seen[subject]
        stale = []
        for (payload, facts, targets), receipt in zip(meta, receipts):
            word = receipt.get("status") if isinstance(receipt, dict) else None
            why = self.stale(payload, facts, now) if word == "appended" else ""
            if why:
                stale.append((payload, why))
                self.log(result="stale", type=payload["type"], delivery=payload["delivery"], reason=why)
                continue
            actions = self.route(payload, facts, targets) if word == "appended" else ()
            if self.source.kind == "meet" and word in ("appended", "duplicate"):
                self.meet_heard(payload["type"])
            self.log(result=word or "no_receipt", type=payload["type"], delivery=payload["delivery"], actions=list(actions))
        if stale:
            # One line for the founders' digest, on the first of them: never one per old alert.
            first = stale[0][0]
            self.log(result="stale_skipped", count=len(stale))
            record = getattr(self.router, "record", None)
            if record is not None:
                record(self.business, [acted_event(self.source.name, first["delivery"], first["subject"], "noted", now,
                                                   about=f"{len(stale)} stale incidents skipped")])
        acks = [ack for ack, _a, _b in done]
        if mail_cursor is not None:
            self._keep_cursor(mail_cursor)
        if acks:
            try:
                status, _raw = self._call(token, "acknowledge", {"ackIds": acks})
            except OSError:
                status = 0
            if status != 200:
                # Not acknowledged: Pub/Sub delivers them again, and the store says duplicate.
                self.log(result="not_acknowledged", status=status, messages=len(acks))
        return "pulled"

    def stale(self, payload: dict, facts: dict, now: float) -> str:
        """Why an incident.opened is not worked, or '' (STALE_SECONDS): its
        close seen, opened over a day before the lab saw it, or closed now
        by Cloud Monitoring's word (the alert's own state, read with the
        broker's identity; a read that fails works it)."""
        if self.source.kind != "pubsub" or payload["type"] != "incident.opened":
            return ""
        if payload["subject"] in self.closed_seen:
            return "closed"
        opened = _parse_iso(payload.get("at"))
        if opened is not None and now - opened > STALE_SECONDS:
            return "old"
        project, incident = facts.get("project"), facts.get("incident")
        if not (isinstance(project, str) and re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
                and isinstance(incident, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", incident)):
            return ""
        try:
            token = self.tokens(self.business, (MONITORING_SCOPE,))
        except Exception:  # noqa: BLE001 - a check that cannot be made works the incident
            return ""
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.http("GET", f"{MONITORING}/projects/{project}/alerts/{incident}", headers, None, 30, 1 << 20)
            state = json.loads(raw or b"{}").get("state") if status == 200 else None
        except (OSError, ValueError, AttributeError, RecursionError):
            state = None
        return "closed" if state == "CLOSED" else ""

    def route(self, payload: dict, facts: dict, targets: dict | None = None) -> tuple:
        """The router, with what a mail's kind decides first: billing mail is
        money, legal mail a brief line, a cloud alert follows the
        `alerts_as` source's rules, and every mail wakes the mail keeper."""
        if self.source.kind != "gmail":
            return self.router.route(self.business, self.source, payload["type"], facts, payload, targets=targets)
        mail = getattr(self.broker, "mail", None)
        if mail is not None:
            mail.ring()
        kind = facts.get("kind")
        if kind == "billing":
            forced = Source(self.source.name, "gmail", "held", "money", rules=(_rule(("money", "brief")),), money_item=self.source.money_item)
            return self.router.route(self.business, forced, payload["type"], facts, payload)
        if kind == "legal":
            forced = Source(self.source.name, "gmail", "held", "legal", rules=(_rule(("brief",)),))
            return self.router.route(self.business, forced, payload["type"], facts, payload)
        if kind == "cloud-alert" and self.source.alerts_as in self.sources:
            alerts = self.sources[self.source.alerts_as]
            # As if it had come through Pub/Sub: an incident opened, its
            # repository from the alert source's map (a mail names no policy:
            # its map's `*`, when it has one), recorded under the mail's own source.
            as_facts = dict(facts)
            repo = alerts.repo_for({})
            if repo:
                as_facts["repo"] = repo
            rule = alerts.rule("incident.opened", as_facts)
            then = rule.then if rule is not None else ()
            if "money" in then:
                then = tuple(a for a in then if a in INFORM_ACTIONS)
            borrowed = Source(self.source.name, "gmail", "held", alerts.cls, rules=(_rule(then, rule.start if rule else True),),
                              max_per_hour=alerts.max_per_hour, max_per_day=alerts.max_per_day, repo_map=alerts.repo_map,
                              escalate_after=alerts.escalate_after, money_item=alerts.money_item)
            return self.router.route(self.business, borrowed, payload["type"], as_facts, payload)
        return self.router.route(self.business, self.source, payload["type"], facts, payload)

    # ---- Meet (Google Workspace Events)

    def _meet_ready(self) -> bool:
        google = getattr(self.broker, "google", None)
        try:
            return bool(google is not None and self.business in google.sites and google.signed_in(self.business, self.source.mailbox or "default"))
        except Exception:  # noqa: BLE001 - an account that cannot be asked is not ready
            return False

    def meet_heard(self, kind: str) -> None:
        """A Meet event was written down: the call keeper checks the calls
        now (meetcalls.py); the subscription's own events renew it now."""
        if kind.startswith("subscription."):
            self.last_watch = None
            return
        calls = getattr(self.broker, "meet_calls", None)
        if calls is not None:
            calls.heard(self.business, kind)

    def _subscriptions_path(self) -> str:
        return os.path.join(self.state_dir, MEET_SUBSCRIPTIONS_NAME) if self.state_dir else ""

    def _kept_subscription(self) -> str:
        try:
            with open(self._subscriptions_path(), encoding="utf-8") as handle:
                name = json.load(handle).get(f"{self.business}/{self.source.name}")
        except (OSError, ValueError, AttributeError):
            return ""
        return name if isinstance(name, str) and _SUBSCRIPTION_NAME_RE.fullmatch(name) else ""

    def _keep_subscription(self, name: str) -> None:
        path = self._subscriptions_path()
        if not path:
            return
        try:
            try:
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                data = {}
            data = data if isinstance(data, dict) else {}
            data[f"{self.business}/{self.source.name}"] = name
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                json.dump(data, handle, sort_keys=True)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="subscription_not_kept", reason=type(error).__name__)

    def subscribe_if_due(self) -> None:
        """The account's Workspace Events subscription to Meet's events,
        kept alive (WATCH_EVERY_SECONDS, daily; it lasts at most seven
        days): renewed (`ttl` 0, the longest Google allows) or reactivated
        when it is there, made when it is not. Its target is the signed-in
        person (`//cloudidentity.googleapis.com/users/<id>`, the id from
        Google's own userinfo), so it carries the calls in every meeting
        space that person owns; it publishes to the source's topic. The
        account's existing Meet scope is what Google asks for; nothing new
        is signed in."""
        now = self.clock()
        if self.last_watch is not None and now - self.last_watch < WATCH_EVERY_SECONDS:
            return
        self.last_watch = now
        from google_desk import GoogleError, account_folder  # beside this file
        google = self.broker.google
        account = self.source.mailbox or "default"
        folder = account_folder(self.business, account)
        granted = google.granted_scopes(self.business, account)
        if granted is not None and MEET_SCOPE not in granted:
            self.log(result="subscription_failed", reason="scope_missing")
            return
        try:
            name = self._kept_subscription()
            held = None
            if name:
                try:
                    held = google._call(folder, "GET", f"{WORKSPACE_EVENTS}/{name}")
                except GoogleError as error:
                    if error.reason != "not_found":
                        raise
            if isinstance(held, dict) and held.get("state") == "SUSPENDED":
                google._call(folder, "POST", f"{WORKSPACE_EVENTS}/{name}:reactivate", body={})
                self.log(result="subscription_reactivated")
            elif isinstance(held, dict) and held.get("state") in ("ACTIVE", None):
                google._call(folder, "PATCH", f"{WORKSPACE_EVENTS}/{name}", {"updateMask": "ttl"}, body={"ttl": "0s"})
                self.log(result="subscription_renewed")
            else:
                self._keep_subscription(self._subscribe(google, folder))
                self.log(result="subscribed")
        except GoogleError as error:
            self.log(result="subscription_failed", reason=error.reason[:40], detail=(getattr(error, "detail", "") or "")[:160] or None)
            self.last_watch = now - WATCH_EVERY_SECONDS + HELD_WAIT_SECONDS   # tried again in ten minutes

    def _subscribe(self, google, folder: str) -> str:
        """Make the subscription, or find the one that is there already
        (Google allows one per target and person: ALREADY_EXISTS). Its name."""
        from google_desk import GoogleError  # beside this file
        who = google._call(folder, "GET", USERINFO).get("sub")
        if not isinstance(who, str) or not _SUB_RE.fullmatch(who):
            raise GoogleError("not_json")
        target = f"//cloudidentity.googleapis.com/users/{who}"
        body = {"targetResource": target, "eventTypes": list(MEET_EVENT_TYPES), "notificationEndpoint": {"pubsubTopic": self.source.topic},
                "payloadOptions": {"includeResource": False}}
        try:
            made = google._call(folder, "POST", f"{WORKSPACE_EVENTS}/subscriptions", body=body)
        except GoogleError as error:
            if error.reason != "conflict":
                raise
            query = f'event_types:"{MEET_EVENT_TYPES[0]}" AND target_resource="{target}"'
            listed = google._call(folder, "GET", f"{WORKSPACE_EVENTS}/subscriptions", {"filter": query}).get("subscriptions") or []
            names = [s.get("name") for s in listed if isinstance(s, dict) and _SUBSCRIPTION_NAME_RE.fullmatch(str(s.get("name") or ""))]
            if not names:
                raise
            return names[0]
        name = ((made.get("response") or {}).get("name") if isinstance(made, dict) else None) or ""
        if not _SUBSCRIPTION_NAME_RE.fullmatch(name):
            # A long-running operation not done yet: its name tells the subscription once it is; the next renewal finds it.
            raise GoogleError("not_done")
        return name

    def follow(self) -> None:
        tries = 0
        while not self.stop.is_set():
            why = self.once()
            if why in ("pulled", "quiet"):
                tries = 0
                continue
            if why in ("held", "no_mailbox", "refused"):
                reason = {"held": f"no cloud identity ({getattr(self, '_held_why', 'unavailable')})",
                          "no_mailbox": "no mailbox" if self.source.kind == "gmail" else "the account is not signed in",
                          "refused": "the subscription refused this identity, or does not exist"}[why]
                self.log(result="held", reason=reason)
                self._sleep(HELD_WAIT_SECONDS)
                continue
            wait = WAITS[min(tries, len(WAITS) - 1)]
            self.log(result="retrying", reason=why, wait=wait)
            self._sleep(wait)
            tries += 1

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self.follow, name=f"pubsub-{self.business}-{self.source.name}", daemon=True)
        thread.start()
        return thread

    # ---- Gmail

    def _desk(self):
        return getattr(self.broker, "mail", None)

    def _folder(self) -> str:
        from google_desk import account_folder  # beside this file
        return account_folder(self.business, self.source.mailbox)

    def _mailbox_ready(self) -> bool:
        desk = self._desk()
        try:
            return bool(desk is not None and desk.on(self.business) and self.source.mailbox in desk.mailboxes(self.business))
        except Exception:  # noqa: BLE001 - a mailbox that cannot be asked is not ready
            return False

    def watch_if_due(self) -> None:
        """users.watch on the mailbox, daily (a watch lasts seven days), to
        the registry's topic, for the inbox."""
        now = self.clock()
        if self.last_watch is not None and now - self.last_watch < WATCH_EVERY_SECONDS:
            return
        self.last_watch = now
        try:
            answer = self._desk().google._call(self._folder(), "POST", f"{GMAIL}/watch",
                                              body={"topicName": self.source.topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"})
        except Exception as error:  # noqa: BLE001 - a watch not renewed is a log line; the next day tries again
            self.log(result="watch_failed", reason=str(getattr(error, "reason", type(error).__name__))[:60])
            return
        history = str(answer.get("historyId", "")) if isinstance(answer, dict) else ""
        if self.cursor is None and _HISTORY_RE.fullmatch(history):
            self._keep_cursor(history)
        self.log(result="watching")

    def _mail_items(self, message: dict, cursor: str | None) -> tuple:
        """(the events of the mail added since the cursor, the cursor after
        them, whether the notification was handled). A Gmail read that fails
        is not handled: the message is left for Pub/Sub to deliver again."""
        data = _data(message)
        noticed = str(data.get("historyId", "")) if isinstance(data, dict) else ""
        if not _HISTORY_RE.fullmatch(noticed):
            self.log(result="refused", reason="not_a_mail_notice", delivery=str(message.get("messageId"))[:40])
            return [], cursor, True
        start = cursor or self.cursor
        if start is None:
            # The first notice: the cursor starts here; nothing before it is an event.
            return [], noticed, True
        if int(noticed) <= int(start):
            return [], start, True
        desk = self._desk()
        folder = self._folder()
        try:
            names = desk._label_names(folder)
            page = desk._get(folder, "history", {"startHistoryId": start, "historyTypes": "messageAdded", "maxResults": "100"})
        except Exception as error:  # noqa: BLE001
            reason = str(getattr(error, "reason", type(error).__name__))[:60]
            if reason == "not_found":
                self.log(result="mail_reset")
                return [], noticed, True
            self.log(result="mail_unread", reason=reason)
            return [], cursor, False
        items, last = [], start
        for record in page.get("history") or []:
            for added in (record.get("messagesAdded") or []) if isinstance(record, dict) else []:
                found = added.get("message") if isinstance(added, dict) else None
                if not isinstance(found, dict) or not _MESSAGE_ID_RE.fullmatch(str(found.get("id", ""))):
                    continue
                labels = [x for x in found.get("labelIds") or [] if isinstance(x, str) and _LABEL_ID_RE.fullmatch(x)]
                if set(labels) & _SKIP_LABELS or len(items) >= MAX_MAIL_PER_NOTICE:
                    continue
                try:
                    item = self._one_mail(desk, folder, names, found["id"], str(found.get("threadId", "")), labels, message)
                except Exception as error:  # noqa: BLE001
                    self.log(result="mail_unread", reason=str(getattr(error, "reason", type(error).__name__))[:60])
                    return [], cursor, False
                if item is not None:
                    items.append(item)
            if isinstance(record, dict) and _HISTORY_RE.fullmatch(str(record.get("id", ""))):
                last = str(record["id"])
        newest = str(page.get("historyId", ""))
        if _HISTORY_RE.fullmatch(newest) and int(newest) > int(last):
            last = newest
        return items, last, True

    def _one_mail(self, desk, folder: str, names: dict, message_id: str, thread_id: str, labels: list, notice: dict) -> dict | None:
        meta = desk._get(folder, f"messages/{message_id}", {"format": "metadata", "metadataHeaders": ["From", "Subject"]})
        headers = {}
        for header in ((meta.get("payload") or {}).get("headers") or []) if isinstance(meta.get("payload"), dict) else []:
            if isinstance(header, dict) and isinstance(header.get("name"), str) and isinstance(header.get("value"), str):
                headers.setdefault(header["name"].lower(), header["value"])
        found = list(_ADDRESS_RE.finditer(headers.get("from", "")))
        sender = found[-1].group(0).lower() if found else ""
        domain = found[-1].group(1).lower() if found else ""
        customer = bool(desk._customer(self.business, self.source.mailbox, labels, names, sender))
        kind = classify(sender, headers.get("subject", ""))
        at = _when(int(meta["internalDate"]) / 1000 if str(meta.get("internalDate", "")).isdigit() else None,
                   _when(notice.get("publishTime"), _iso(self.clock())))
        return mail_item(self.source, message_id, thread_id if _MESSAGE_ID_RE.fullmatch(thread_id) else "", at,
                         "" if customer or not _DOMAIN_RE.fullmatch(domain) else domain, kind)

    # ---- the mail cursor, across a restart (numbers only)

    def _cursor_path(self) -> str:
        return os.path.join(self.state_dir, MAIL_CURSORS_NAME) if self.state_dir and self.source.kind == "gmail" else ""

    def _cursor_key(self) -> str:
        return f"{self.business}/{self.source.name}"

    def _read_cursor(self) -> str | None:
        path = self._cursor_path()
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        value = data.get(self._cursor_key()) if isinstance(data, dict) else None
        return value if isinstance(value, str) and _HISTORY_RE.fullmatch(value) else None

    def _keep_cursor(self, cursor: str) -> None:
        if self.cursor is not None and int(cursor) < int(self.cursor):
            return
        self.cursor = cursor
        path = self._cursor_path()
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        data[self._cursor_key()] = cursor
        try:
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                json.dump(data, handle, sort_keys=True)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="cursor_not_kept", reason=type(error).__name__)


def _rule(then: tuple, start: bool = True) -> Rule:
    return Rule((), (), tuple(then), start)


def start_pullers(broker, config, router, state_dir: str = "") -> list:
    """One puller per held source that is on (relay.EventsConfig.held_sources)."""
    pullers = [PubSubPuller(broker, business, source, router, sources=config.businesses.get(business, {}), state_dir=state_dir)
               for business, source in config.held_sources()]
    for puller in pullers:
        puller.start()
    return pullers
