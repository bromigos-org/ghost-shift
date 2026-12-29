"""Three kinds of trouble as the event bus's own events (docs/events.md,
"Alerts that reach the founders"), written by the tick's session
step, so the store's notice maker tells the company's channel in fixed words
(sessions/outbound.py `event_line`):

* **The GitHub allowance** (`github-allowance`): a tick whose Plan ended for
  lack of allowance, or did not run because what is left is under the reserve
  kept for runs' publishes (scripts/plan.py `no_allowance`), leaves
  ALLOWANCE_FILE beside its plan; the session step sends one `event.received`
  and its `event.acted` money (`alert: allowance`, when the allowance
  returns). Its delivery is the reset's hour and its content the window's
  own, so it is one event, and one message, per reset window however many
  ticks find it out (what was left stays in the tick's summary).
* **A shift doctor's finding** (`shift-doctor`): a `block` finding (the
  doctor's alert level) its last run still found, first seen at least
  FINDING_AFTER ago, from the doctor's saved state (each finding's check,
  severity and since): one `event.received` and an `event.acted`
  escalated (`alert: finding`), once per finding and since.

Each event is made from its facts alone, as of when it came due, so every
tick's copy is the same (the store's `duplicate`, never a conflict).
* **A lab alarm** (`lab-alarms`): an Alertmanager alert firing in the lab, as
  the doctor read it through the broker's Prometheus queries (`lab_alarms`)
  and kept in its state with when it first saw it, that names this business
  or no company (the lab as a whole is the owner's company's): once firing
  past its severity's time (ALARM_AFTER), the same pair (`alert: alarm`).

The fourth source, a provider's balance, quota or budget alert, comes
through the broker's Pub/Sub intake (broker/pubsub.py `provider_facts`).
An event carries identities and fixed facts only: a check's or an alarm's
name, a severity, times, counts. Never a finding's text, an alert's summary
or description, or anything a person or an outsider wrote.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import sessionids

ALLOWANCE_FILE = "allowance.json"
ALLOWANCE_SOURCE, DOCTOR_SOURCE, ALARM_SOURCE = "github-allowance", "shift-doctor", "lab-alarms"
# A doctor's finding at alert level goes out once it has stood this long.
FINDING_AFTER = timedelta(hours=2)
# A lab alarm goes out once it has fired this long, by its severity.
ALARM_AFTER = {"critical": timedelta(minutes=30), "warning": timedelta(hours=2), "info": timedelta(hours=6), "none": timedelta(hours=6)}
# A doctor's state older than this says nothing about now: nothing is sent from it.
STATE_FRESH = timedelta(hours=3)
MAX_ALERTS = 20
BROKER = ("system", "tick")
_CHECK_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_ALARM_RE = re.compile(r"[A-Za-z][A-Za-z0-9_:]{0,79}")
_COMPANY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_TIME_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _session(tenant: str, source: str) -> dict:
    anchor = f"events:{source}"
    return {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "events", "title": f"Events: {source}"}


def _pair(tenant: str, source: str, kind: str, subject: str, delivery: str, at: datetime, facts: dict, act: str, acted: dict) -> list:
    """The bus's `event.received` and the store's `event.acted` for it, as
    the broker's router writes them (broker/relay.py), in the source's
    standing session."""
    session = _session(tenant, source)
    received = {"source": source, "type": kind, "subject": subject, "delivery": delivery, "at": _iso(at),
                "facts": [{"name": k, "value": v} for k, v in facts.items() if isinstance(v, str) and v][:8]}
    done = {"source": source, "delivery": delivery, "subject": subject, "act": act, "at": _iso(at), **{k: v for k, v in acted.items() if v is not None}}
    return [{"type": "event.received", "session": session, "occurred_at": _iso(at), "actor": {"kind": BROKER[0], "id": BROKER[1]},
             "source": {"adapter": "events", "key": f"events/{source}/{delivery}"}, "class": "index", "payload": received},
            {"type": "event.acted", "session": session, "occurred_at": _iso(at), "actor": {"kind": BROKER[0], "id": BROKER[1]},
             "source": {"adapter": "events", "key": f"events/{source}/{delivery}/{act}"}, "class": "index", "payload": done}]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------ the GitHub allowance

def allowance_record(remaining, reset, why: str) -> dict | None:
    """What scripts/plan.py leaves beside its plan when the allowance stopped
    it: {schema, remaining, reset, why} (why: `planning`, the allowance ran
    out while planning; `reserve`, under the reserve before it). None when
    the reset is not known: a window with no end is no window."""
    if isinstance(reset, (int, float)) and not isinstance(reset, bool) and 1e9 < reset < 1e11:
        reset = _iso(datetime.fromtimestamp(reset, timezone.utc))
    elif isinstance(reset, datetime):
        reset = _iso(reset)
    if not isinstance(reset, str) or _time(reset) is None or why not in ("planning", "reserve"):
        return None
    left = remaining if isinstance(remaining, int) and not isinstance(remaining, bool) and 0 <= remaining < 10 ** 7 else None
    return {"schema": 1, "remaining": left, "reset": reset, "why": why}


def write_allowance(plan_out: str, record: dict | None) -> None:
    """ALLOWANCE_FILE beside the plan's path (its directory), for the session
    step; nothing when there is no record or no plan path."""
    if not plan_out or not record:
        return
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(plan_out)), ALLOWANCE_FILE), "w", encoding="ascii") as handle:
            json.dump(record, handle)
    except OSError:
        pass


def read_allowance(plan_path: str) -> dict | None:
    """ALLOWANCE_FILE beside the plan's path, checked, or None."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(plan_path)), ALLOWANCE_FILE), encoding="ascii") as handle:
            data = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    return allowance_record(data.get("remaining"), data.get("reset"), data.get("why"))


def allowance_events(tenant: str, record: dict | None, at: datetime) -> list:
    """The allowance's pair, keyed by the reset's hour: once per window."""
    record = allowance_record((record or {}).get("remaining"), (record or {}).get("reset"), (record or {}).get("why")) if isinstance(record, dict) else None
    if record is None:
        return []
    reset = _time(record["reset"])
    delivery = "reset-" + reset.strftime("%Y%m%dT%H")
    # The same content from every tick of the window (the window's start, its reset), so a later tick's
    # copy is the store's `duplicate`, never a conflict: what was left and why stay in the tick's own summary.
    return _pair(tenant, ALLOWANCE_SOURCE, "allowance.out", "github/allowance", delivery, reset - timedelta(hours=1), {"reset": record["reset"]}, "money",
                 {"alert": "allowance", "resets_at": record["reset"]})


# ------------------------------------------------------------ the shift doctor

def doctor_events(tenant: str, state: dict | None, now: datetime) -> list:
    """Each `block` finding of the doctor's state its last run still found,
    first seen FINDING_AFTER ago or more: once per finding and since."""
    if not isinstance(state, dict):
        return []
    updated = _time(state.get("updated_at"))
    if updated is None or now - updated > STATE_FRESH:
        return []
    out = []
    for key, entry in sorted((state.get("findings") or {}).items()) if isinstance(state.get("findings"), dict) else []:
        if not isinstance(entry, dict) or entry.get("severity") != "block" or entry.get("last_seen") != state.get("updated_at"):
            continue
        check, since = entry.get("check"), _time(entry.get("first_seen"))
        if not (isinstance(check, str) and _CHECK_RE.fullmatch(check)) or since is None or now - since < FINDING_AFTER:
            continue
        subject = f"finding/{_digest(str(key))}"
        delivery = f"{_digest(str(key))}-{since.strftime('%Y%m%dT%H%M%S')}"
        # Made from the finding and its since alone, as of when it came due: every tick's copy is the same event.
        facts = {"check": check, "severity": "block", "since": _iso(since)}
        out += _pair(tenant, DOCTOR_SOURCE, "finding.open", subject, delivery, since + FINDING_AFTER, facts, "escalated",
                     {"alert": "finding", "check": check, "severity": "block", "since": _iso(since), "after": int(FINDING_AFTER.total_seconds() // 60)})
        if len(out) >= 2 * MAX_ALERTS:
            break
    return out


# ------------------------------------------------------------ lab alarms

def alarm_events(tenant: str, business: str, state: dict | None, now: datetime) -> list:
    """Each lab alarm the doctor last read firing (its state's `lab_alarms`),
    of this business or of the lab as a whole, firing past its severity's
    time: once per alarm and since."""
    if not isinstance(state, dict) or not isinstance(state.get("lab_alarms"), dict):
        return []
    held = state["lab_alarms"]
    as_of = _time(held.get("as_of"))
    if as_of is None or now - as_of > STATE_FRESH:
        return []
    out = []
    for entry in held.get("alarms") or []:
        if not isinstance(entry, dict):
            continue
        alarm, severity, since = entry.get("alarm"), entry.get("severity"), _time(entry.get("since"))
        company = entry.get("company")
        if not (isinstance(alarm, str) and _ALARM_RE.fullmatch(alarm)) or severity not in ALARM_AFTER or since is None:
            continue
        if company and (not isinstance(company, str) or not _COMPANY_RE.fullmatch(company) or company != business):
            continue          # another company's alarm: its own lab notices tell it
        if now - since < ALARM_AFTER[severity]:
            continue
        subject = f"alarm/{alarm}"[:120]
        delivery = f"{_digest(alarm + '|' + str(entry.get('namespace') or ''))}-{since.strftime('%Y%m%dT%H%M%S')}"
        facts = {"alarm": alarm, "severity": severity, "since": _iso(since), **({"company": company} if company else {})}
        due = since + ALARM_AFTER[severity]
        out += _pair(tenant, ALARM_SOURCE, "alarm.firing", subject, delivery, due, facts, "escalated",
                     {"alert": "alarm", "alarm": alarm, "severity": severity, "since": _iso(since), "after": int(ALARM_AFTER[severity].total_seconds() // 60)})
        if len(out) >= 2 * MAX_ALERTS:
            break
    return out


def lab_alarm_readings(series: list | None, previous: dict | None, now: datetime) -> dict | None:
    """The doctor's state's `lab_alarms` from its lab query `lab_alarms`
    (Prometheus `ALERTS{alertstate="firing"}` by alertname, severity,
    namespace and company): {as_of, alarms: [{alarm, severity, namespace,
    company, since}]}, `since` kept from the last run for an alarm still
    firing, else now. The last run's when the lab could not be read; None
    before any."""
    if series is None:
        kept = (previous or {}).get("lab_alarms")
        return kept if isinstance(kept, dict) else None
    before = {}
    for entry in ((previous or {}).get("lab_alarms") or {}).get("alarms") or []:
        if isinstance(entry, dict):
            before[(entry.get("alarm"), entry.get("namespace") or "")] = entry.get("since")
    alarms = []
    for item in series:
        labels = item.get("labels") if isinstance(item, dict) else None
        if not isinstance(labels, dict):
            continue
        alarm = labels.get("alertname")
        if not isinstance(alarm, str) or not _ALARM_RE.fullmatch(alarm) or alarm in ("Watchdog", "InfoInhibitor"):
            continue
        severity = labels.get("severity") if labels.get("severity") in ALARM_AFTER else "none"
        namespace = labels.get("namespace") if isinstance(labels.get("namespace"), str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", labels["namespace"]) else ""
        company = labels.get("company") if isinstance(labels.get("company"), str) and _COMPANY_RE.fullmatch(labels["company"]) else ""
        since = before.get((alarm, namespace))
        entry = {"alarm": alarm, "severity": severity, "since": since if _time(since) else _iso(now)}
        if namespace:
            entry["namespace"] = namespace
        if company:
            entry["company"] = company
        alarms.append(entry)
    alarms.sort(key=lambda e: (e["since"], e["alarm"]))
    return {"as_of": _iso(now), "alarms": alarms[:100]}
