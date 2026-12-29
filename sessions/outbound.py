"""The founders' notices, out to Slack or Discord (docs/sessions.md, "Out to
Slack or Discord").

The store already decides who is told what (the notice maker). This is
one more reader of those notices: for each founder who turned it on (their
`outbound` setting in `/v1/me/notify`), the notices of the kinds they chose
become messages in an outbox, which the company's account broker takes on
the writers' port and posts to the company's incoming webhook. The lab
sends out and nothing calls in: no reply in Slack or Discord can start
work or answer a card; every message links to the thing in BRODEC or on
the board, where decisions stay, signed in.

What a message holds: the store's own fixed lines (each notice's
`because`, made from templates), fixed words of steps, and links. Never a
call's words, a customer's personal data, a secret or anyone's free text.

Kinds a founder chooses (`what`):
  reserved      a question only they may decide (money, secrets, legal
                terms, sending in their name), with the steps
  tags          an agent tagged them (`tag.made`)
  lead_decided  the lead answered a card for them; it can be undone
  digest        a morning and an evening list of what waits on them

How often (`cadence`): `now` (a burst within FOLD_SECONDS is one message),
`hourly` (at the top of the next hour), `digest` (only in the two digests).
Quiet hours are the notice's own: a held notice goes out when its hold
ends. A message the broker could not deliver is offered again after
BACKOFF_MINUTES, then marked failed (the broker shows "not delivering").

The company's must-see kinds (MUST_SEE), one message to the company's own
channel, not per founder, on by default as soon as the company has a
channel connected; only an owner turns one off, on the record:
  money   every model account of an engine out (work waits), a budget or
          the GitHub allowance spent (the tick's event, once a reset
          window), a provider's balance, quota or budget alert (provider,
          product, kind, threshold), a money alert from the event bus
          (never acted on)
  stuck   work that stopped for a person after the engine's own retries,
          and that nothing, the lead included, moved in STUCK_GRACE_MINUTES
  alert   a lab alert the lab forwarded to a person rather than acted on
          (a credential its service refused or that expires soon; a cloud
          alert the agents did not handle in time, from the event bus; a
          shift doctor's alert-level finding, or a lab alarm, unhandled past
          its time, by its check's or alarm's name)
Each line and step is made here from facts, in fixed words.

And one fixed test message (`test`), which a founder asks for on a named
channel through the connections receiver, to prove the whole path.
"""

from __future__ import annotations

import re

from datetime import datetime, timedelta, timezone

KINDS = ("reserved", "tags", "lead_decided", "digest")
CADENCES = ("now", "hourly", "digest")
FOLD_SECONDS = 30
FOLD_MOST = 10                    # must-see lines in one message: as many as Discord shows (broker/notify.py)
DIGEST_TIMES = ("08:00", "18:00")
BACKOFF_MINUTES = (1, 2, 5, 15, 60)
TAKE_SECONDS = 300          # a message taken and not answered for this long is offered again
MAX_ITEMS = 20              # a message lists at most this many; the rest is a count
STEPS = {
    "reserved": ("Open it in BRODEC or on the board, signed in.", "Only you can decide it; nothing happens until you do."),
    "tags": ("Open it in BRODEC or on the board to see why.",),
    "lead_decided": ("Open its card in BRODEC or on the board to undo it.",),
}
_KIND_OF_PRIORITY = {"tag": "tags", "lead_decided": "lead_decided"}
# A notice channel's connection name: Slack's or Discord's incoming webhook,
# the company's (`notify_slack`) or a named one (`notify_slack_nick`). The
# broker's rule (broker/notify.py `_NAME_RE`; tests/test_connect.py holds the
# two equal); the store and the connections receiver share this one.
CHANNEL_RE = re.compile(r"notify_(slack|discord)(_[a-z0-9][a-z0-9_]{0,30})?")

# The company's must-see kinds (above).
MUST_SEE = ("money", "stuck", "alert")
MUST_SEE_STEPS = {
    "money": ("Open it in BRODEC or on the board, signed in: only a founder adds money or credits.",),
    "alert": ("Open it in BRODEC or on the board, signed in: the lab did not act on it by itself.",),
    "stuck": ("Open its card in BRODEC or on the board to decide it.",),
}
# How long stopped work waits for anything else to move it (a retry, the
# lead's answer, the card keeper) before the company's channel hears of it.
STUCK_GRACE_MINUTES = 30
# A channel the broker said it holds, within this long, counts as connected
# (the broker says so with every take, every few seconds).
HELD_SECONDS = 600
ENGINE_WORDS = {"claude": "Claude", "codex": "Codex"}
# The connections whose trouble is an alert (docs/connections.md: every group
# but the budgets, whose spending is money).
ALERT_GROUPS = ("workspace", "mail", "tracker", "code", "models", "tools", "social")
ALERT_STATES = {"needs_signin": "needs signing in again: its service refused it",
                "refused": "was refused by its service",
                "expiring": "expires soon"}
# A test the broker has not taken in this long: the broker is not taking (it
# takes every few seconds while it runs).
TEST_TAKE_SECONDS = 60
# Failures in a row before a channel is "not delivering" (broker/notify.py FAILING_AFTER).
NOT_DELIVERING_AFTER = 3
TEST_STEPS = ("Nothing to do: a founder asked for this test.",)
_NUMBER = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,6})?")
_UNIT = re.compile(r"[A-Za-z$]{1,10}")
_PERIODS = ("day", "week", "month")
_ID = re.compile(r"[a-z][a-z0-9_.-]{0,59}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TITLE_CHARS = 48


class Invalid(ValueError):
    pass


def check(value) -> dict | None:
    """A founder's `outbound` setting as sent: None (off) or {what, cadence}."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"what", "cadence"}:
        raise Invalid("prefs_outbound_not_valid")
    what = value.get("what", list(KINDS))
    cadence = value.get("cadence", "now")
    if (not isinstance(what, list) or len(what) > len(KINDS) or len(set(what)) != len(what) or not all(w in KINDS for w in what)
            or cadence not in CADENCES):
        raise Invalid("prefs_outbound_not_valid")
    return {"what": [k for k in KINDS if k in what], "cadence": cadence}


def kind_of(priority: str, reserved: bool) -> str | None:
    if priority == "request":
        return "reserved" if reserved else None
    return _KIND_OF_PRIORITY.get(priority)


def due(cadence: str, base: datetime) -> datetime:
    """When an item that may go out at `base` goes, by the founder's cadence."""
    if cadence == "hourly":
        return (base + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    return base + timedelta(seconds=FOLD_SECONDS)


def item(kind: str, line: str, open_path: str, steps: tuple | list | None = None, key: str | None = None) -> dict:
    """One line of a message. `steps`, the item's own fixed steps (a stuck
    item's facts), else its kind's; `key`, the store's own handle for it
    (never sent: a must-see item is told once, and taken out when its work
    moves on)."""
    out = {"kind": kind, "line": line[:160], "open": open_path[:200]}
    if steps:
        out["steps"] = [str(s)[:200] for s in steps][:4]
    if key:
        out["key"] = key[:200]
    return out


# -- the company's must-see lines: fixed words from facts ------------------------

def _moment(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _when(value, zone) -> str:
    moment = _moment(value)
    return moment.astimezone(zone).strftime("%a %H:%M %Z") if moment else "its reset"


def engine_word(engine: str) -> str:
    return ENGINE_WORDS.get(engine, "model")


def money_all_out(engine: str, count: int, until, zone) -> str:
    """Every model account of an engine is resting: work waits."""
    return (f"Every {engine_word(engine)} account is resting ({count} of {count}): work waits until {_when(until, zone)}, "
            f"or until more credit is added.")[:160]


def budget_spent(entry: dict) -> str | None:
    """A budget row of the broker's Connections list (`budget.<connection>`)
    whose period is spent: the line, or None when it is not spent or its
    numbers are not plain numbers."""
    budget = entry.get("budget") if isinstance(entry, dict) else None
    ident = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(budget, dict) or not isinstance(ident, str) or not ident.startswith("budget.") or not _ID.fullmatch(ident):
        return None
    total, spent, left = (budget.get(k) for k in ("budget", "spent", "left"))
    if not all(isinstance(v, str) and _NUMBER.fullmatch(v) for v in (total, spent, left)) or float(total) <= 0 or float(left) > 0:
        return None
    unit = budget.get("unit") if isinstance(budget.get("unit"), str) and _UNIT.fullmatch(budget["unit"]) else ""
    period = budget.get("period") if budget.get("period") in _PERIODS else "period"
    return f"The {ident[len('budget.'):]} budget is spent: {spent} of {total} {unit} this {period}. Its acts are refused until more is added."[:160]


def no_allowance(reset, zone, remaining=None) -> str:
    """The engine's GitHub allowance ran out or fell under its reserve
    (scripts/plan.py `no_allowance`): the tick's `event.acted` money with
    `alert: allowance` (agentlib/alertevents.py), at most once a reset
    window by its delivery."""
    left = f" ({remaining} calls left)" if isinstance(remaining, int) and not isinstance(remaining, bool) and 0 <= remaining < 10 ** 7 else ""
    return f"The GitHub allowance is used up{left}: the tick plans nothing until {_when(reset, zone)}."[:160]


# A provider's alert, by its kind (docs/events.md, "Provider alerts"): fixed words each.
PROVIDER_ALERTS = ("balance", "quota", "budget")
_PRODUCT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,59}")


def provider_alert(provider: str, what: str, product=None, threshold=None) -> str | None:
    """A provider's balance, quota or budget alert, from the facts the cloud
    alert intake kept (broker/pubsub.py: provider, product, kind, threshold):
    the line, or None when a fact is not one these words take."""
    if not (isinstance(provider, str) and _ID.fullmatch(provider)) or what not in PROVIDER_ALERTS:
        return None
    product = title_words(product) if isinstance(product, str) and _PRODUCT.fullmatch(product) else ""
    at = f" ({threshold}%)" if isinstance(threshold, int) and not isinstance(threshold, bool) and 0 < threshold <= 1000 else ""
    of = f" for {product}" if product else ""
    return {"balance": f"{provider} says its balance{of} is low{at}: add credit before work stops.",
            "quota": f"{provider} says its quota{of} is nearly used{at}: work stops when it runs out.",
            "budget": f"{provider} says the budget{of} passed its threshold{at}: only a founder adds money."}[what][:160]


# A shift doctor's finding at alert level, unhandled past its time
# (scripts/agentlib/alertevents.py): named by its check, never its text.
_CHECK = re.compile(r"[a-z][a-z0-9_]{0,39}")
# A lab alarm (Alertmanager's alertname, through the lab's Prometheus) and its severities.
_ALARM = re.compile(r"[A-Za-z][A-Za-z0-9_:]{0,79}")
ALARM_SEVERITIES = ("critical", "warning", "info", "none")


def _hours(minutes) -> str:
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        return "a while"
    return f"{minutes // 60} h" if minutes >= 60 else f"{minutes} min"


def doctor_finding(check: str, after) -> str | None:
    """A shift doctor's check that has found trouble for `after` minutes,
    and nothing it or the ghosts did cleared it."""
    if not (isinstance(check, str) and _CHECK.fullmatch(check)):
        return None
    return f"The shift doctor's check {check.replace('_', ' ')} has found trouble for {_hours(after)}, and nothing cleared it."[:160]


def lab_alarm(alarm: str, severity: str, after) -> str | None:
    """A lab alarm firing for `after` minutes, unresolved: its name, its
    severity, from fixed words."""
    if not (isinstance(alarm, str) and _ALARM.fullmatch(alarm)) or severity not in ALARM_SEVERITIES:
        return None
    level = "" if severity == "none" else f" ({severity})"
    return f"The lab alarm {alarm}{level} has fired for {_hours(after)} and is not resolved. The lab did not fix it by itself."[:160]


_EVENT_SOURCE = re.compile(r"[a-z][a-z0-9-]{0,30}")


def _about(payload: dict) -> str:
    """An event's `about` (the alert policy's name or the sender's domain, an
    allowlisted fact the broker kept) as a cleaned title: one line, at most
    TITLE_CHARS, any address taken out."""
    return title_words(payload.get("about") or "") if isinstance(payload.get("about"), str) else ""


def event_money(payload: dict) -> str | None:
    """A money alert from the event bus (`event.acted` money: a balance, a
    bill, a budget, a plan limit, a purchase): told, never acted on."""
    source = payload.get("source") if isinstance(payload, dict) else None
    if not (isinstance(source, str) and _EVENT_SOURCE.fullmatch(source)):
        return None
    about = _about(payload)
    return (f"A money alert came in through {source}" + (f": {about}" if about else "") +
            ". Nothing was done about it: only a founder adds money or credits.")[:160]


def event_unhandled(payload: dict) -> str | None:
    """An alert from the event bus nothing handled (`event.acted` escalated):
    its ticket not started or resolved in the time the registry gives, or no
    repository to file it in at all."""
    source = payload.get("source") if isinstance(payload, dict) else None
    if not (isinstance(source, str) and _EVENT_SOURCE.fullmatch(source)):
        return None
    about = _about(payload)
    after = payload.get("after")
    when = f"in {after // 60} h" if isinstance(after, int) and after >= 60 and after % 60 == 0 else \
        f"in {after} min" if isinstance(after, int) and after > 0 else "at all"
    return (f"An alert from {source}" + (f" ({about})" if about else "") + f" was not handled {when}. The lab did not fix it by itself.")[:160]


def event_line(payload: dict, zone) -> tuple | None:
    """What an `event.acted` tells the company's channel: (kind, line), or
    None. A money act with structured facts (`alert`: a provider's balance,
    quota or budget, or the GitHub allowance) in its own fixed words, else
    the bus's money line; an escalation of a shift doctor's finding or a lab
    alarm by its check or alarm, else the bus's unhandled line."""
    if not isinstance(payload, dict):
        return None
    act, alert = payload.get("act"), payload.get("alert")
    if act == "money":
        if alert == "allowance":
            line = no_allowance(payload.get("resets_at"), zone, payload.get("remaining"))
        elif alert in PROVIDER_ALERTS:
            line = provider_alert(payload.get("provider"), alert, payload.get("product"), payload.get("threshold")) or event_money(payload)
        else:
            line = event_money(payload)
        return ("money", line) if line else None
    if act == "escalated":
        if alert == "finding":
            line = doctor_finding(payload.get("check"), payload.get("after"))
        elif alert == "alarm":
            line = lab_alarm(payload.get("alarm"), payload.get("severity"), payload.get("after"))
        else:
            line = event_unhandled(payload)
        return ("alert", line) if line else None
    return None


def credential_alert(entry: dict) -> str | None:
    """A connection of the broker's list that its service refused or that
    expires soon: the lab cannot sign in again or rotate it by itself, so it
    is forwarded to a person. None for anything else."""
    if not isinstance(entry, dict) or entry.get("group") not in ALERT_GROUPS or entry.get("state") not in ALERT_STATES:
        return None
    ident = entry.get("id")
    if not (isinstance(ident, str) and _ID.fullmatch(ident)) or ident == "fleet" or ident.startswith(("notify.", "budget.")):
        return None
    return f"The {ident} connection {ALERT_STATES[entry['state']]}. The lab cannot fix this itself."[:160]


def title_words(title: str) -> str:
    """A ticket's title as the store's fixed lines carry one (keeping.py
    `_title`, the digest's): one line, at most TITLE_CHARS, with any email
    address taken out (a customer's personal data never goes out). The
    caller has already redacted secrets."""
    words = " ".join(_EMAIL.sub("[an address]", str(title or "")).split())
    return words[:TITLE_CHARS - 1].rstrip() + "…" if len(words) > TITLE_CHARS else words


def stuck(name: str, whose: str, label: str, facts: dict, lead: dict, rule: str) -> tuple:
    """(line, steps) for work that stopped for a person: what it is, what was
    tried (the engine's tries, the lead's part, the rule that made it a
    person's), all from counts and fixed words."""
    line = f"{name} stopped and needs {'the owner' if whose == 'owner' else 'the coordinator'}: {label}."
    tried = (f"Tried {facts.get('attempts', 0)} times; the reviewer sent it back {facts.get('sent_back', 0)} times; "
             f"its checks failed {facts.get('checks_failed', 0)} times.")
    grace = STUCK_GRACE_MINUTES
    if lead.get("choices"):
        by_lead = f"The lead tried it again {lead['choices']} times by itself; it stopped again."
    elif lead.get("read"):
        by_lead = "The lead read its card again and found it truly needs a person."
    elif lead.get("never"):
        by_lead = "The lead may not decide it: it is in the owner's own lane."
    elif lead.get("state") == "on":
        by_lead = f"The lead answers these cards, and did not move this one in {grace} minutes."
    else:
        by_lead = f"The lead does not answer these cards yet; nothing moved it in {grace} minutes."
    return line[:160], (tried, by_lead, rule, MUST_SEE_STEPS["stuck"][0])


STUCK_RULES = {
    "owner_lane": "Rule: its kind is kept for the owner by policy.",
    "owner": "Rule: a stopped ticket is the owner's when its kind or title makes it his.",
    "coordinator": "Rule: what went wrong is an engineering call, so it is the coordinator's.",
    "nobody": "Rule: nobody coordinates this company, so it is the owner's.",
}


def test_item(company: str) -> dict:
    return item("test", f"Test from your lab: notices for {company[:80]} reach this channel.", "", TEST_STEPS)


# The one line under every message whose links open the Lab board: the board
# is only on the home network and its private network, so a founder away
# from both is not surprised by a link that does not load.
PRIVATE_NOTE = "Links open the Lab board on your private network."


def link(base: str, open_path: str) -> str:
    """A store route (/c/<company>/s/<session>[...]) under the link base. A
    base ending in `#` is a page that routes by its hash (the Lab board:
    https://board.example.org/#c/<company>/s/<session>)."""
    if not base:
        return open_path
    if base.endswith("#"):
        return base + open_path.lstrip("/")
    return base.rstrip("/") + open_path


_EXPIRES = re.compile(r" · expires [0-9]{2}:[0-9]{2} [A-Za-z0-9+:-]{1,8}$")


def refresh(item: dict, live: dict) -> dict:
    """An item that names an expiry, as its card says it now (`live`: open
    path to the card's line; a question's path is its own), or, when the card
    is gone (answered, expired), without an expiry that can only have passed.
    Any other item is sent as it was made."""
    line = item.get("line", "")
    if not _EXPIRES.search(line):
        return item
    now = live.get(item.get("open"))
    return dict(item, line=(now if now and _EXPIRES.search(now) else _EXPIRES.sub("", line))[:160])


def message(company: str, kind: str, items: list, link_base: str) -> dict:
    """The message the broker posts, as words it formats for Slack or
    Discord: fixed lines, fixed steps, links, and the fixed note on where
    the links open. Nothing else."""
    shown = items[:MAX_ITEMS]
    titles = {"digest": f"{company}: what waits on you", "hourly": f"{company}: the last hour", "must_see": f"{company}: for the founders",
              "test": "Test from your lab"}
    out = {"schema": 1, "company": company[:80], "kind": kind,
           "title": titles.get(kind, f"{company} needs you")[:120],
           "items": [{"kind": i["kind"], "line": i["line"], "link": link(link_base or "", i["open"]) if i.get("open") else "",
                      "steps": list(i["steps"]) if isinstance(i.get("steps"), list) else list(STEPS.get(i["kind"], MUST_SEE_STEPS.get(i["kind"], ())))}
                     for i in shown],
           "more": max(0, len(items) - len(shown))}
    if link_base and any(i.get("open") for i in shown):
        out["note"] = PRIVATE_NOTE
    return out


def digest_slots(now: datetime, zone, last: datetime | None) -> list:
    """The digest times (in the founder's zone) passed since `last` (or
    in the last ten minutes, the first time), newest last, as UTC."""
    local = now.astimezone(zone)
    since = (last or now - timedelta(minutes=10)).astimezone(zone)
    out = []
    for day in (local.date() - timedelta(days=1), local.date()):
        for hhmm in DIGEST_TIMES:
            hour, minute = (int(x) for x in hhmm.split(":"))
            slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
            if since < slot <= local:
                out.append(slot.astimezone(timezone.utc))
    return out
