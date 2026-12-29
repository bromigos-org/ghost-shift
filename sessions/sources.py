"""Two things the store did not hold until the dashboards asked for them
(docs/sessions.md, "Accounts and releases"):

* the model accounts' usage: one `account.usage` per account in the
  company's standing session `accounts:<engine>` (adapter `accounts`), from
  the status feed's `accounts[]` (the Accounts ledger's latest usage line);
* what each project shipped: one `release.published` per release or deploy
  in the project's standing session `release:<repository number>` (adapter
  `release`), from the plan's `shipped` (agentlib/shipments.py: a published
  GitHub release, or a deploy workflow's successful run on the default
  branch, each with the pull requests it carried, by merge commit).

Part of the session store's image, beside sessions.py. Standard library
only, and nothing of sessions.py, like overview.py and tracker.py. The
tick sends both every tick; the store writes a reading only when it changed,
and a release once (its key). No projection table: the reads take the
latest event per account, and every release, through the index of events by
company, type and time (migration 010).

No decision reads any of it. Display only.

And the event bus (docs/events.md): one `event.received` per thing that
happened at an outside source (a GitHub delivery, a Pub/Sub message, a new
feed item), in the company's standing session `events:<source>` (adapter
`events`), keyed `events/<source>/<delivery>` so the same delivery is one
event however often it comes. The account broker writes it before anything
acts on it; its payload is the event's identity, never what the source said.
"""

from __future__ import annotations

import hashlib
import json
import re

__all__ = ["USAGE_TYPE", "RELEASE_TYPE", "FLEET_TICK", "EVENT_TYPE", "ACTED_TYPE", "ACTS", "TYPES", "ADAPTERS", "KEY_RES", "ANCHOR_PREFIX", "KINDS", "check_payload", "unchanged", "usage", "releases"]

USAGE_TYPE, RELEASE_TYPE = "account.usage", "release.published"
# What wakes the system (sessions/wakes.py): a trigger's definition, and one
# of its firings that only the tick sees.
WAKE_DEFINED, WAKE_FIRED = "wake.defined", "wake.fired"
# One tick's fleet reading (docs/sessions.md, "The fleet"): the work slots,
# the runs on each runner set, the ready tickets and whether the tick went
# through, beside its firing in `wakes:engine`, keyed `wakes/tick/<run>/fleet`.
FLEET_TICK = "fleet.tick"
FLEET_KEY_RE = re.compile(r"wakes/tick/([1-9][0-9]{0,18})/fleet")
FLEET_SETS = ("lane", "amd64", "public")
FLEET_ACTS = ("success", "failure", "skipped", "cancelled")
MAX_FLEET_RUNNERS = 12
MAX_LEAD_MAY = 400                 # the stopped tickets a tick says the Lead may move (scripts/agentlib/unstickplan.py MAX_MAY)
# The event bus (docs/events.md): one thing that happened at an outside source,
# and what the broker's router did for it (a ticket filed, closed or noted, a
# money notice, an escalation to the founders), keyed by the alert's own
# delivery, so the alert links to its ticket and the ticket to its pull request.
EVENT_TYPE = "event.received"
ACTED_TYPE = "event.acted"
ACTS = ("ticket", "waiting", "filed", "noted", "closed", "dropped", "unmapped", "money", "escalated", "direct", "restored")
TYPES = (USAGE_TYPE, RELEASE_TYPE, WAKE_DEFINED, WAKE_FIRED, FLEET_TICK, EVENT_TYPE, ACTED_TYPE)
# The adapter each type comes with, and the anchor it writes to: each adapter
# writes only its own types, only there, and nothing else does.
ADAPTERS = {USAGE_TYPE: "accounts", RELEASE_TYPE: "release", WAKE_DEFINED: "wakes", WAKE_FIRED: "wakes", FLEET_TICK: "wakes", EVENT_TYPE: "events",
            ACTED_TYPE: "events"}
ANCHOR_PREFIX = {"accounts": "accounts:", "release": "release:", "wakes": "wakes:", "events": "events:"}
# The standing sessions' kinds (migrations 013, 015 and 061).
KINDS = {"accounts": "accounts", "release": "release", "wakes": "wakes", "events": "events"}
# `accounts/<engine>/<account>/<sha256 of the reading>`; a reading that comes
# back to one the account had before is keyed `…#<seq>`, as the feed's.
# The engines: each Claude account, the ChatGPT plan (`codex`), each Copilot
# account and the lab's models (sessions/plans.py).
USAGE_ENGINES = ("claude", "codex", "copilot", "lab")
USAGE_KEY_RE = re.compile(r"accounts/(claude|codex|copilot|lab)/([0-9a-z][0-9a-z_-]{0,19})/[0-9a-f]{64}")
# `release/<repository number>/<release|deploy>/<tag or run id>`.
RELEASE_KEY_RE = re.compile(r"release/([1-9][0-9]{0,18})/(release|deploy)/([A-Za-z0-9][A-Za-z0-9._+-]{0,63})")
# `wakes/<trigger>/def/<sha256 of the definition>` or `wakes/<trigger>/<what fired>`.
WAKE_KEY_RE = re.compile(r"wakes/([a-z][a-z0-9_]{0,39})/(?:def/[0-9a-f]{64}|[A-Za-z0-9][A-Za-z0-9._#/-]{0,99})")
# `events/<source>/<delivery>`: the registry's name for the source and the
# source's own delivery id (or one the broker derives from the fact: a feed
# item's link hash, a Pub/Sub message id).
EVENT_SOURCE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
EVENT_KEY_RE = re.compile(r"events/([a-z][a-z0-9-]{0,30})/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})")
# `events/<source>/<the alert's delivery>/<act>`: one record per act.
ACTED_KEY_RE = re.compile(r"events/([a-z][a-z0-9-]{0,30})/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})/(" + "|".join(ACTS) + ")")
# Either, as the `events` adapter's key (sessions.py SOURCE_KEYS).
EVENTS_KEY_RE = re.compile(EVENT_KEY_RE.pattern + "(?:/(?:" + "|".join(ACTS) + "))?")
EVENT_KIND_RE = re.compile(r"[a-z][a-z0-9_.]{0,47}")
EVENT_SUBJECT_RE = re.compile(r"[!-~]{1,120}")
EVENT_FACT_RE = re.compile(r"[a-z][a-z0-9_]{0,29}")
MAX_EVENT_FACTS, MAX_EVENT_REFS = 8, 10
KEY_RES = {"accounts": USAGE_KEY_RE, "release": RELEASE_KEY_RE, "wakes": WAKE_KEY_RE, "events": EVENTS_KEY_RE}
# How the store counts a trigger's firings (sessions/wakes.py `RULES`).
COUNTED_BY = ("fired", "work_starts", "review_starts", "verdicts", "schedule_runs", "wrapup_runs", "answers", "choices", "notes", "intake",
              "directions", "feedback", "editions_published", "sessions_registered", "outside")
STATES = ("available", "resting")
MAX_PRS = 250


def digest_of(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str | None:
    """What an `account.usage` or a `release.published` must hold beyond the
    payload allowlist: the reason it is refused, in fixed words, or None."""
    if kind == EVENT_TYPE:
        return check_event(payload, anchor, key)
    if kind == ACTED_TYPE:
        return check_acted(payload, anchor, key)
    if kind == FLEET_TICK:
        return check_fleet(payload, anchor, key)
    base = key.split("#", 1)[0] if kind != WAKE_FIRED else key
    if kind in (WAKE_DEFINED, WAKE_FIRED):
        found = WAKE_KEY_RE.fullmatch(key.split("#", 1)[0] if kind == WAKE_DEFINED else key)
        if found is None or anchor != "wakes:engine":
            return "wake_key_names_another_trigger"
        if payload.get("trigger") != found.group(1):
            return "wake_payload_names_another_trigger"
        if kind == WAKE_DEFINED:
            if "/def/" not in key:
                return "wake_key_names_another_trigger"
            if payload.get("counted_by") not in COUNTED_BY or not payload.get("name"):
                return "wake_definition_not_valid"
        elif "/def/" in key or payload.get("at") is None:
            return "wake_firing_not_valid"
        return None
    if kind == USAGE_TYPE:
        found = USAGE_KEY_RE.fullmatch(base)
        if found is None or anchor != f"accounts:{found.group(1)}":
            return "usage_key_names_another_account"
        if payload.get("engine") != found.group(1) or payload.get("account") != found.group(2):
            return "usage_payload_names_another_account"
        if payload.get("state") not in STATES:
            return "usage_state_not_known"
        used = payload.get("used_pct")
        if used is not None and not 0 <= used <= 1000:
            return "usage_not_valid"
        # Copilot's credits and the lab's load (sessions/plans.py): counts, never below nothing.
        if any(payload.get(k) is not None and not 0 <= payload[k] < 10 ** 9 for k in ("used", "limit")) or \
                (payload.get("load_pct") is not None and not 0 <= payload["load_pct"] <= 100):
            return "usage_not_valid"
        if payload.get("as_of") is None:
            return "usage_needs_as_of"
        return None
    found = RELEASE_KEY_RE.fullmatch(base)
    if found is None or anchor != f"release:{found.group(1)}":
        return "release_key_names_another_project"
    if payload.get("repo_id") != int(found.group(1)) or payload.get("kind") != found.group(2) or payload.get("id") != found.group(3):
        return "release_payload_names_another_release"
    if payload.get("at") is None:
        return "release_needs_a_time"
    if len({p.get("pr") for p in payload.get("prs") or []}) != len(payload.get("prs") or []) or any(not p.get("pr") or p["pr"] < 1
                                                                                                 for p in payload.get("prs") or []):
        return "release_prs_not_valid"
    return None


def check_event(payload: dict, anchor: str, key: str) -> str | None:
    """What an `event.received` must hold beyond the payload allowlist: its
    key, anchor and payload name the same source and delivery; its type and
    subject are short identifiers; its facts are named, at most eight, each
    once. The reason it is refused, in fixed words, or None."""
    found = EVENT_KEY_RE.fullmatch(key)
    if found is None or anchor != f"events:{found.group(1)}":
        return "event_key_names_another_source"
    if payload.get("source") != found.group(1) or payload.get("delivery") != found.group(2):
        return "event_payload_names_another_delivery"
    if not isinstance(payload.get("type"), str) or not EVENT_KIND_RE.fullmatch(payload["type"]):
        return "event_type_not_valid"
    if not isinstance(payload.get("subject"), str) or not EVENT_SUBJECT_RE.fullmatch(payload["subject"]):
        return "event_subject_not_valid"
    if payload.get("at") is None:
        return "event_needs_a_time"
    facts = payload.get("facts") or []
    names = [f.get("name") for f in facts]
    if len(facts) > MAX_EVENT_FACTS or len(set(names)) != len(names) or any(not isinstance(n, str) or not EVENT_FACT_RE.fullmatch(n) for n in names):
        return "event_facts_not_valid"
    if any(not EVENT_SUBJECT_RE.fullmatch(r) for r in payload.get("refs") or []):
        return "event_refs_not_valid"
    return None


def check_acted(payload: dict, anchor: str, key: str) -> str | None:
    """What an `event.acted` must hold beyond the payload allowlist: its key,
    anchor and payload name the same source, alert and act. The reason it is
    refused, in fixed words, or None."""
    found = ACTED_KEY_RE.fullmatch(key)
    if found is None or anchor != f"events:{found.group(1)}":
        return "event_key_names_another_source"
    if payload.get("source") != found.group(1) or payload.get("delivery") != found.group(2) or payload.get("act") != found.group(3):
        return "event_payload_names_another_act"
    if not isinstance(payload.get("subject"), str) or not EVENT_SUBJECT_RE.fullmatch(payload["subject"]):
        return "event_subject_not_valid"
    if payload.get("at") is None:
        return "event_needs_a_time"
    return None


def age_s(stamp, now) -> int | None:
    """How old a reading is, in seconds, from its `as_of` (an ISO time), or None."""
    from datetime import datetime, timezone
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        at = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0, int((now - at).total_seconds()))


def windows_of(payload: dict, now) -> dict:
    """An account's two windows as every read answers them (docs/sessions.md,
    "Accounts and releases"): `week` (the binding window the reading names)
    and `five_hour` (None until a run reported it), each with its reading's
    age in seconds, so no surface shows an old number as current."""
    week = {"used_pct": payload.get("used_pct"), "window": payload.get("window"), "resets_at": payload.get("resets_at"),
            "as_of": payload.get("as_of"), "age_s": age_s(payload.get("as_of"), now)}
    five = None
    if payload.get("five_hour_pct") is not None:
        five = {"used_pct": payload.get("five_hour_pct"), "resets_at": payload.get("five_hour_resets_at"), "as_of": payload.get("five_hour_as_of"),
                "age_s": age_s(payload.get("five_hour_as_of"), now)}
    return {"week": week, "five_hour": five}


def reading(payload: dict) -> dict:
    """What makes an account's reading itself. A reading with no usage
    (no `used_pct`) has no time of its own: its `as_of` is the feed's, which
    moves every tick, so it is left out (agentlib/storesources.py keys it the
    same way)."""
    return payload if payload.get("used_pct") is not None else {k: v for k, v in payload.items() if k != "as_of"}


def unchanged(conn, tenant_id: str, kind: str, payload: dict) -> bool:
    """An account's reading the store already has as its latest is not
    written again, whatever its key: the tick sends every account every
    tick. A release is written once by its key, so it is never `unchanged`."""
    if kind == WAKE_DEFINED:
        # A trigger's definition the store already has as its latest: the tick
        # sends every one every tick.
        row = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND type = 'wake.defined' AND payload->>'trigger' = %s "
                           "ORDER BY occurred_at DESC, recorded_at DESC LIMIT 1", (tenant_id, payload.get("trigger"))).fetchone()
        return row is not None and digest_of(row[0] or {}) == digest_of(payload)
    if kind != USAGE_TYPE:
        return False
    row = conn.execute(
        "SELECT payload FROM event WHERE tenant_id = %s AND type = 'account.usage' AND payload->>'engine' = %s AND payload->>'account' = %s "
        "ORDER BY occurred_at DESC, recorded_at DESC LIMIT 1", (tenant_id, payload.get("engine"), payload.get("account"))).fetchone()
    return row is not None and digest_of(reading(row[0] or {})) == digest_of(reading(payload))


def check_fleet(payload: dict, anchor: str, key: str) -> str | None:
    """A tick's fleet reading: its own tick's key, in `wakes:engine`, with
    its time; counts never below nothing; slots with both numbers or none;
    never more started than were ready."""
    found = FLEET_KEY_RE.fullmatch(key)
    if found is None or anchor != "wakes:engine" or payload.get("run_id") != int(found.group(1)):
        return "fleet_key_names_another_tick"
    if payload.get("at") is None:
        return "fleet_needs_at"
    counts = [payload.get(k) for k in ("started", "ready")]
    slots = payload.get("slots") or {}
    counts += [slots.get("in_use"), slots.get("capacity")]
    for row in payload.get("runners") or []:
        counts += [row.get(k) for k in ("running", "queued", "max")]
    if any(c is not None and not 0 <= c < 10 ** 6 for c in counts):
        return "fleet_not_valid"
    if slots and (slots.get("in_use") is None or slots.get("capacity") is None):
        return "fleet_not_valid"
    if payload.get("started") is not None and payload.get("ready") is not None and payload["started"] > payload["ready"]:
        return "fleet_not_valid"
    return None


# ------------------------------------------------------------------ reading

def usage(conn, tenant) -> list:
    """Each account's latest reading: [(session_id, occurred_at, payload)]."""
    return conn.execute(
        "SELECT DISTINCT ON (payload->>'engine', payload->>'account') session_id, occurred_at, payload FROM event "
        "WHERE tenant_id = %s AND type = 'account.usage' ORDER BY payload->>'engine', payload->>'account', occurred_at DESC, recorded_at DESC",
        (tenant.id,)).fetchall()


def releases(conn, tenant, since) -> tuple:
    """(every release or deploy at or after `since`: [(session_id, payload)]
    in time order, the repository numbers that have any release or deploy
    at all: the projects whose shipping the store can tell)."""
    rows = conn.execute("SELECT session_id, payload FROM event WHERE tenant_id = %s AND type = 'release.published' AND occurred_at >= %s "
                        "ORDER BY occurred_at, seq", (tenant.id, since)).fetchall()
    tracked = {int(r[0]) for r in conn.execute(
        "SELECT DISTINCT payload->>'repo_id' FROM event WHERE tenant_id = %s AND type = 'release.published' AND payload->>'repo_id' IS NOT NULL",
        (tenant.id,)).fetchall() if r[0] and r[0].isdigit()}
    return [(s, p or {}) for s, p in rows], tracked
