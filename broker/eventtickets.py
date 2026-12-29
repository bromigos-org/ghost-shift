"""Tickets the event bus files for an alert (docs/events.md, "Subscribers":
`ticket`), until the tick says what became of each.

The router (relay.py `Router`) hands one ticket per incident here, in the
shared shape (docs/tickets.md), built by code from the event's allowlisted
facts: never a word an outsider wrote. The broker keeps it and rings the
business's bell. The tick takes the waiting tickets (`POST
/v1/events/tickets`, its identity token), writes each down as a ghost
tickets request line of source `event` and decides it by policy.yml as it
decides a ghost's (start, propose, never, every cap and lane), and reports
what became of each (`POST /v1/events/results`).

  * **One per incident.** Keyed by the source and the event's subject
    (`incident/<id>`): another alert for the same incident counts on it and
    files nothing more.
  * **Capped per source.** At most the source's `max_per_hour` and
    `max_per_day` tickets are handed to the tick; past either, a ticket
    waits (`waiting`) and goes when the window frees. Nothing is dropped.
  * **Closed by its incident.** An incident that closes before its ticket
    reached the tick is dropped (nothing to do); one already filed is
    handed to the tick to close (when nothing was started for it) or to
    note on its issue.
  * **Regrouped.** Tickets that waited under an older key (one per lab
    alert, before one per group) are folded into one per group, and those of
    a namespace the source skips are dropped (`regroup`), so a flood of them
    heals by itself, with no hand clear.
  * **Escalated.** A ticket not started and not closed within the source's
    `escalate_after` (default two hours) is handed to the router once, for
    the founders' channel.
  * **Watched while it fires.** Each filed ticket keeps when its incident
    was last seen firing (`seen`: a new event, or Alertmanager's repeat,
    `still_firing`) and what the router's watch did on its tracker item
    (`watch`, relay.py `Router.alert_watch`). An incident that fires again
    after it closed opens its ticket again (a new spell; a ticket dropped
    before the tick took it waits again).

Kept KEEP_SECONDS from its last news (a group still seen firing keeps its
ticket), in memory and in the broker's state file (state.py), so
a restart neither files an incident twice nor forgets an escalation.
Standard library only.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time

__all__ = ["EventTickets", "parse_results", "ticket_key", "OUTCOMES", "CLOSED", "KEEP_SECONDS", "MAX_PENDING", "ENTRY_FIELDS", "MAX_LOGGED"]

KEEP_SECONDS = 7 * 86400


def _utc(at) -> str:
    """A time as the tick reads one (YYYY-MM-DDTHH:MM:SSZ), or ''."""
    if not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
MAX_PENDING = 50                 # tickets handed to the tick and not yet decided, per business
# What a builder reads of each entry (`EventTickets.entries`, the broker's `alert_ticket_entries` line):
# its bus key and state, never the ticket's text, its subject, its delivery or its facts.
ENTRY_FIELDS = ("key", "source", "made", "state", "outcome", "close", "closed", "firing", "since", "ended", "seen", "at", "spells")
MAX_LOGGED = 100                 # entries in one `alert_ticket_entries` line; more are written as further parts of it
MAX_KEPT = 500                   # entries kept per business
MAX_RESULTS = 40
HOUR, DAY = 3600, 86400
# What the tick says became of a ticket (as for the desk's, desktickets.py).
OUTCOMES = ("recorded", "started", "proposed", "never")
FINAL = ("started", "proposed", "never")
# What the tick did when the incident closed: closed the ticket (nothing
# was started for it), or noted the close on it.
CLOSED = ("closed", "noted")
_KEY_RE = re.compile(r"e[0-9a-f]{24}")
_OVER = "over"  # beside a business's entries in the snapshot: what resolved with no ticket kept; no entry's key looks like it
_REF_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_RULE_RE = re.compile(r"[a-z0-9._() ,#-]{1,60}")
_URL_RE = re.compile(r"https://[^\s<>\"]{1,500}")
_MADE_RE = re.compile(r"ghost/[0-9]{1,15}/event/[1-9]")


def ticket_key(source: str, subject: str) -> str:
    """The ticket's key: one per source and subject (an incident)."""
    return "e" + hashlib.sha256(f"{source}\n{subject}".encode("utf-8")).hexdigest()[:24]


def parse_results(data) -> list | None:
    """The tick's report, `{"results": [...]}`, each entry held to its shape,
    or None. An entry is an outcome (`key`, `outcome`, `rule`, `ref`, `url`,
    `made`: `made` with `recorded` and only with it), or a close (`key`,
    `closed`: closed or noted, `ref`)."""
    if not isinstance(data, dict) or set(data) != {"results"} or not isinstance(data["results"], list) or len(data["results"]) > MAX_RESULTS:
        return None
    out = []
    for entry in data["results"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not _KEY_RE.fullmatch(entry["key"]):
            return None
        if "closed" in entry:
            if set(entry) - {"key", "closed", "ref"} or entry["closed"] not in CLOSED:
                return None
            if entry.get("ref") is not None and not (isinstance(entry["ref"], str) and _REF_RE.fullmatch(entry["ref"])):
                return None
            out.append({"key": entry["key"], "closed": entry["closed"], "ref": entry.get("ref")})
            continue
        if set(entry) - {"key", "outcome", "rule", "ref", "url", "made"} or entry.get("outcome") not in OUTCOMES:
            return None
        if (entry["outcome"] == "recorded") != (isinstance(entry.get("made"), str) and bool(_MADE_RE.fullmatch(entry["made"]))):
            return None
        for name, pattern in (("rule", _RULE_RE), ("ref", _REF_RE), ("url", _URL_RE)):
            if entry.get(name) is not None and not (isinstance(entry[name], str) and pattern.fullmatch(entry[name])):
                return None
        out.append({k: entry.get(k) for k in ("key", "outcome", "rule", "ref", "url", "made")})
    return out


LEVELS = {"critical": 3, "warning": 2, "info": 1}


def firing_of(entry: dict) -> dict:
    """{alert name: severity} of a lab alert group's names firing now (a list from before: severity unknown)."""
    held = entry.get("firing") or {}
    return dict(held) if isinstance(held, dict) else {str(name): "" for name in held}


_SPELL_RE = re.compile(r"-(20[0-9]{6}T[0-9]{6}Z)(?:-|$)")


def spell_of(delivery: str) -> str:
    """When a lab alert's event's spell began, from its delivery (`am-<key>-<start>...`), or ''."""
    found = _SPELL_RE.search(str(delivery or ""))
    return found.group(1) if found else ""


def last_news(entry: dict) -> float:
    """When this ticket was last heard of; it is kept a week from then. A group that still fires (`seen`) keeps it, and
    so does every resolve (`told`; the one that closes it too): a repeat sent late, after the last alert resolved, finds
    a closed ticket and never none (`EventTickets.unheld` would file it again)."""
    closed = entry.get("closed")
    times = (entry["at"], entry.get("seen"), entry.get("told"), closed.get("at") if isinstance(closed, dict) else None)
    return max(float(t) for t in times if isinstance(t, (int, float)))


# A group not heard of for so long is not taken for firing: Alertmanager repeats one that fires every few hours.
FRESH_SECONDS = 26 * 3600


def silent(entry: dict, now: float) -> bool:
    """Does this ticket stand open for an alert nothing said fires for FRESH_SECONDS? Its resolve never came
    (2026-12-26: ticket 4357 stood as firing three days after its alert was gone)."""
    return entry["closed"] is None and entry["state"] != "dropped" and bool(entry.get("firing")) and now - last_news(entry) >= FRESH_SECONDS


def fire(entry: dict, names: dict, delivery: str = "") -> list:
    """These names fire, each at the severity and from the spell this telling says (it is
    the group as it is now): kept on the entry (`firing`, `since`). Returns the names taken."""
    held = firing_of(entry)
    since, ended = dict(entry.get("since") or {}), entry.get("ended") or {}
    taken = []
    for name, level in names.items():
        if spell_of(delivery) and spell_of(delivery) <= ended.get(name, ""):
            continue            # a late repeat of a spell that already resolved never fires it again
        taken.append(name)
        # Alertmanager tells a group as it is now: this telling's spell and severity are what fires
        # (a newer spell, or an older failure still firing once the newer one's alerts resolved).
        if spell_of(delivery):
            since[name] = spell_of(delivery)
        held[name] = level or ""
    entry["firing"], entry["since"] = held, since
    return taken


def severity_now(entry: dict) -> str:
    """The highest severity of what fires now in a lab alert's group ('' when none of it
    says one), else, for a ticket that keeps no names, its facts'."""
    firing = firing_of(entry)
    if not firing:
        return str((entry.get("facts") or {}).get("severity") or "")
    levels = [level for level in firing.values() if level]
    return max(levels, key=lambda v: LEVELS.get(v, 0)) if levels else ""


def was_filed(entry: dict) -> None:
    """A ticket dropped because its alert resolved before the tick took it, that the tick was filing at that
    moment: it stands in the tracker, so it is no dropped one. Its watch closes it there, and it opens again
    when its alert does. 2026-12-26: 34 such stood in Backlog though their alerts were over, up to eight days,
    and three whose alert fired again were never started."""
    if entry["state"] == "dropped" and entry.get("made"):
        entry["state"] = "closed" if entry["closed"] is not None else "pending"


class EventTickets:
    """The event bus's tickets per business (the module's docstring)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict = {}       # business -> {key: entry}
        self._full: dict = {}        # business -> {source: when the list was last full and told}
        self._over: dict = {}        # business -> {(key, alert name): when it last resolved with no ticket kept}, the newest MAX_KEPT
        # business -> False while this broker has not yet read what fires since it started (`awaiting`,
        # `known`; relay.py `AlertsAtStart`): the tick then hears that whether its alerts fire is not known.
        self._known: dict = {}

    def awaiting(self, businesses) -> None:
        """This broker has just started: what fires is not known until it has asked once."""
        with self._lock:
            for business in businesses:
                self._known[business] = False

    def known(self, business: str) -> None:
        """What fires was read once (or could not be for too long: the saved state stands)."""
        with self._lock:
            self._known[business] = True

    def reopen_firing(self, business: str, source_name: str, subject: str, names: dict, delivery: str, now: float) -> str:
        """What fires now, as asked at the start ("reopened" | "seen" | ""): a filed ticket the bus closed by
        itself while its group still fires opens again as a new spell (its watch looks at it at once); one
        a person or VECTOR closed never does; an open one is seen firing (kept past the week); any other,
        or none, is left to Alertmanager's own webhooks."""
        key = ticket_key(source_name, subject)
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None or entry["state"] == "dropped":
                return ""
            if entry["closed"] is not None:
                watch = entry.get("watch") or {}
                # Only one the bus closed by itself (an alert's resolve): never one a person or VECTOR closed
                # (their cancel, as the watch read it), for Prometheus lists an alert Alertmanager silenced as
                # firing, and the broker cannot ask Alertmanager for its silences.
                if not entry.get("made") or not (entry["closed"] or {}).get("delivery") or watch.get("word") or watch.get("person_reopened"):
                    return ""
                self._refire(business, entry, delivery, now)
                fire(entry, names, delivery)
                entry["seen"] = now
                return "reopened"
            entry["seen"] = now
            return "seen"

    def ask_silent(self, business: str, source_name: str, firing: set, now: float) -> int:
        """Have the watch look at each filed ticket whose alert went silent (`silent`) and is not among what fires
        now (`firing`: every group's subject, as asked at the start): two witnesses that it is over though no
        resolve came. The watch reads the item and says what becomes of it (relay.py `_watch_one`)."""
        with self._lock:
            asked = [e for e in self._items.get(business, {}).values() if e["source"] == source_name and e.get("made") and silent(e, now)
                     and e["subject"] not in firing]
            for entry in asked:
                entry["watch"] = dict(entry.get("watch") or {}, silent=True, due=True, settled=False)
            return len(asked)

    def close_silent(self, business: str, key: str, spell: int, now: float) -> dict | None:
        """Close one that is still silent in that spell; the entry, or None when news came meanwhile. `seen` says that
        no resolve came: should it fire after all, Alertmanager's next repeat opens it again (`unheld`)."""
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None or int(entry.get("spells") or 1) != spell or not silent(entry, now):
                return None
            entry["closed"], entry["firing"] = {"delivery": f"{entry['delivery']}-silent", "at": now, "seen": last_news(entry)}, {}
            entry["watch"] = dict(entry.get("watch") or {}, silent=None)
            return dict(entry)

    # ---- in

    def add(self, business: str, source, subject: str, delivery: str, ticket: dict, now: float, start: bool = True,
            filed_is_enough: bool = False, names: dict | None = None, facts: dict | None = None, merge=None) -> tuple:
        """("queued" | "waiting" | "known" | "full", the entry). `source` is
        the registry's (its name, caps and escalate_after). `filed_is_enough`:
        a decision someone has once its ticket is filed, so it is escalated
        only while it is not. `names` (a lab alert's group): {alert name:
        severity} firing in it, kept until each one's resolve (`close`); `facts` its
        allowlisted facts. `merge(entry, facts)` (the router's, under this
        lock, so two webhooks at once lose nothing): a known ticket's facts
        merged with these, and its ticket said again from them while the tick
        has not taken it; it returns (facts, ticket or None)."""
        key = ticket_key(source.name, subject)
        with self._lock:
            self._sweep(now)
            mine = self._items.setdefault(business, {})
            if key in mine:
                entry = mine[key]
                entry["alerts"] += 1
                ended = entry.get("ended") or {}
                late = bool(names) and all(spell_of(delivery) and spell_of(delivery) <= ended.get(name, "") for name in names)
                if entry["closed"] is not None and (delivery != entry["delivery"] or entry["closed"].get("seen")) and not late:
                    # A new spell of an incident that had closed (a lab alert's group fires
                    # again): its ticket is open again, never swallowed by the old one. A late
                    # telling of a spell that already resolved is none.
                    self._refire(business, entry, delivery, now)
                news = not names or bool(fire(entry, names, delivery))
                if news:
                    entry["seen"] = now      # news that it fires (a late repeat of a resolved name is none)
                if news and facts and merge is not None:
                    merged, ticket = merge(dict(entry), facts)
                    entry["facts"] = merged
                    if ticket is not None and entry["state"] in ("waiting", "pending") and entry["outcome"] is None and entry["made"] is None:
                        entry["ticket"] = ticket
                return "known", dict(entry)
            # What resolved while no ticket was kept (`close`): old news here too, also when it resolved a moment ago.
            over = {name: at for (held, name), at in self._over.get(business, {}).items() if held == key}
            if names and spell_of(delivery) and all(spell_of(delivery) <= over.get(name, "") for name in names):
                return "known", None
            if sum(1 for e in mine.values() if e["state"] in ("pending", "waiting")) >= MAX_PENDING or len(mine) >= MAX_KEPT:
                return "full", None
            entry = {"key": key, "source": source.name, "subject": subject, "delivery": delivery, "ticket": ticket, "start": bool(start),
                     "at": now, "released": None, "state": "waiting", "alerts": 1, "outcome": None, "rule": None, "ref": None, "url": None,
                     "made": None, "closed": None, "close": None, "escalated": False, "escalate_after": int(source.escalate_after),
                     "max_per_hour": int(source.max_per_hour), "max_per_day": int(source.max_per_day), "direct": None,
                     **({"filed_is_enough": True} if filed_is_enough else {}),
                     **({"facts": dict(facts)} if facts else {}), **({"ended": over} if over else {})}
            if names:
                fire(entry, names, delivery)
            mine[key] = entry
            self._release(business, now)
            return ("queued" if entry["state"] == "pending" else "waiting"), dict(entry)

    def _refire(self, business: str, entry: dict, delivery: str, now: float) -> None:
        # The new spell's facts start afresh: a cleared critical alert does not make the next warning urgent.
        # When each name last resolved (`ended`) is kept: a late repeat of it never fires it again.
        # A GitHub issue the tick closed with nothing run on it (`closed`): the new spell is a new ticket.
        reissue = entry.get("close") == "closed" and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}", str(entry.get("ref") or "")))
        entry.update(closed=None, close=None, delivery=delivery, refired=now, spells=int(entry.get("spells") or 1) + 1, facts={}, firing={}, since={})
        if reissue:
            entry.update(outcome=None, rule=None, ref=None, url=None, made=None)
        if (entry["state"] == "dropped" or reissue) and entry["made"] is None and entry["outcome"] is None:
            # It never reached the tick, or its issue was closed with nothing done: it waits again, as a new ticket would.
            entry.update(state="waiting", released=None, at=now, escalated=False)
            self._release(business, now)
        else:
            # Filed: the new spell is counted from now (kept KEEP_SECONDS, escalated if nobody starts it).
            entry.update(at=now, escalated=False)
            if entry["state"] == "closed":
                entry["state"] = "pending"
        # What the watch did is the last spell's: this one is watched afresh (its keys carry the spell).
        watch = entry.get("watch") or {}
        entry["watch"] = {**{k: watch[k] for k in ("plane", "set_order", "person_reopened", "word") if watch.get(k)}, "due": True, "refired": now}

    def unheld(self, business: str, source_name: str, subject: str, names: dict, delivery: str) -> bool:
        """Does this spell, which fires now, have no ticket at all: none is kept for its subject, or the one kept closed
        with an earlier spell? The router files it then, as if the spell were new. 2026-12-21: the session store's
        restart alarm fired for a day and a half; its ticket of 12-17 had closed on 12-18, a broker from before
        `_refire` took the new spell for a known one, and every repeat after that was a `duplicate` nobody looked at.
        A late repeat of a spell that resolved is never one."""
        key, spell = ticket_key(source_name, subject), spell_of(delivery)
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None:
                over = self._over.get(business, {})
                return bool(spell) and any(spell > over.get((key, name), "") for name in names)
            if entry["closed"] is None:
                return False
            if entry["closed"].get("seen"):
                # Closed with no resolve (`close_silent`), and here is word that it fires: the same spell opens it again too.
                return any(not spell or spell > (entry.get("ended") or {}).get(name, "") for name in names)
            if entry.get("ended"):
                # Each name by its own last resolve: another alert of the workload may have begun before this ticket's.
                return bool(spell) and any(spell > entry["ended"].get(name, "") for name in names)
            # Closed by a broker from before `ended`: only the spells it was about are known.
            return bool(spell) and spell > max(spell_of(entry["delivery"]), spell_of(entry["closed"].get("delivery")))

    def still_firing(self, business: str, source_name: str, subject: str, now: float, names: dict | None = None, delivery: str = "",
                     facts: dict | None = None, merge=None) -> bool:
        """Alertmanager sent a group that still fires again (the store's
        `duplicate`, which routes nothing): its ticket is seen firing now, and
        the router's watch looks at it on its next pass. False when there is
        no such ticket."""
        with self._lock:
            entry = self._items.get(business, {}).get(ticket_key(source_name, subject))
            if entry is None or entry["closed"] is not None:
                return False
            if names and not fire(entry, names, delivery):
                return False         # a late repeat of a name that resolved: no news
            entry["seen"] = now
            if facts and merge is not None:
                # What fires may have changed (another spell of the name): the facts, and the waiting ticket, follow.
                merged, ticket = merge(dict(entry), facts)
                entry["facts"] = merged
                if ticket is not None and entry["state"] in ("waiting", "pending") and entry["outcome"] is None and entry["made"] is None:
                    entry["ticket"] = ticket
            if entry.get("made"):
                entry["watch"] = dict(entry.get("watch") or {}, due=True)
            return True

    def current(self, business: str, key: str) -> dict | None:
        """A ticket as it is now (a copy), or None."""
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            return dict(entry) if entry is not None else None

    def watched(self, business: str, source_name: str) -> list:
        """The source's tickets the tick filed (a creation key, `made`), for
        the router's watch over their items (relay.py `Router.alert_watch`)."""
        with self._lock:
            return [dict(e) for e in sorted(self._items.get(business, {}).values(), key=lambda e: e["at"])
                    if e["source"] == source_name and e.get("made") and e["state"] != "dropped"]

    def open_subjects(self, business: str, source_name: str, begins: str) -> list:
        """The subjects of the source's tickets that begin so and whose incident is still open."""
        with self._lock:
            return [e["subject"] for e in sorted(self._items.get(business, {}).values(), key=lambda e: e["at"])
                    if e["source"] == source_name and e["closed"] is None and e["state"] != "dropped" and str(e["subject"]).startswith(begins)]

    def note_watch(self, business: str, key: str, spell: int | None = None, **fields) -> None:
        """What the router's watch saw and did on a ticket's item, kept with it;
        with `spell`, only while the ticket is still in that spell (a refire
        meanwhile is watched afresh)."""
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is not None and (spell is None or int(entry.get("spells") or 1) == spell):
                entry["watch"] = dict(entry.get("watch") or {}, **fields)

    def close(self, business: str, source_name: str, subject: str, delivery: str, now: float, names: tuple = (), rest=None,
              ended: str = "") -> tuple:
        """The incident closed. ("dropped" | "closing" | "already" | "firing" |
        "unknown", the entry): `dropped`, its ticket never reached the tick
        (nothing to do); `closing`, the tick will close or note it; `firing`,
        only some of the group's alerts resolved (`names`: a workload's
        alerts come in several webhooks, one per alert name), so it stays open;
        `rest(entry)` (the router's) then gives (facts, ticket) of what still
        fires, the ticket taken while the tick has not taken it. `ended`
        (YYYYMMDDTHHMMSSZ): when the resolve ended, so a late one of an
        older spell leaves a newer firing of its name alone."""
        key = ticket_key(source_name, subject)
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None:
                over = self._over.setdefault(business, {})
                for name in names if ended else ():
                    over[(key, name)] = max(ended, over.pop((key, name), ""))
                while len(over) > MAX_KEPT:
                    del over[next(iter(over))]
                return "unknown", None
            # A resolve late for an older spell (it ended before the name's newest firing began)
            # never ends that newer firing. `ended`: when it ended, as a delivery spells it; kept
            # for each name it ends, whatever the ticket's state, so a late repeat never fires it again.
            since = entry.get("since") or {}
            gone = {name for name in names if not (ended and since.get(name, "") > ended)}
            if ended and names:
                # Kept for every name it tells of, a late one too: a firing of a spell that ended is old news.
                held = entry.get("ended") or {}
                entry["ended"], entry["told"] = {**held, **{name: max(ended, held.get(name, "")) for name in names}}, now
            if names and entry.get("firing") is None:
                entry["firing"] = {}     # a ticket from before: its alert's news (this resolve) is now kept, so the watch sees it
            if entry["closed"] is not None:
                return "already", dict(entry)
            if names and entry.get("firing"):
                entry["firing"] = {name: level for name, level in firing_of(entry).items() if name not in gone}
                if entry["firing"]:
                    if rest is not None:
                        facts, ticket = rest(dict(entry))
                        entry["facts"] = facts
                        if entry["state"] in ("waiting", "pending") and entry["outcome"] is None and entry["made"] is None:
                            entry["ticket"] = ticket
                    return "firing", dict(entry)
            entry["closed"] = {"delivery": delivery, "at": now}
            if entry["state"] in ("waiting", "pending") and entry["made"] is None:
                entry["state"] = "dropped"
                return "dropped", dict(entry)
            return "closing", dict(entry)

    def _release(self, business: str, now: float) -> list:
        """Hand waiting tickets to the tick as each source's caps allow,
        oldest first. Returns the entries released now."""
        mine = self._items.get(business, {})
        released = []
        for entry in sorted((e for e in mine.values() if e["state"] == "waiting"), key=lambda e: e["at"]):
            gone = [e["released"] for e in mine.values() if e["source"] == entry["source"] and e["released"] is not None]
            if (sum(1 for t in gone if now - t < HOUR) >= entry["max_per_hour"]
                    or sum(1 for t in gone if now - t < DAY) >= entry["max_per_day"]):
                continue
            entry["state"], entry["released"] = "pending", now
            released.append(dict(entry))
        return released

    def entries(self, business: str, now: float, limit: int | None = None) -> list:
        """What a builder reads of the business's entries (docs/events.md, "Reading the alert tickets' entries"):
        each by its bus key (`key`, and `made`, the tick's creation key once it wrote the ticket down), its
        `state`, the tick's `outcome` and `close`, when its incident `closed` (UTC, '' while open), which alert
        names fire now at which severity (`firing`), when each one's spell began (`since`) and last resolved
        (`ended`), when it was last `seen` firing and filed (`at`), and its `spells`. Every entry the business
        keeps (at most MAX_KEPT), the newest news first; `limit` cuts it only when a caller asks. Never the
        ticket's text, its subject, delivery or facts (ENTRY_FIELDS)."""
        with self._lock:
            self._sweep(now)
            mine = sorted(self._items.get(business, {}).values(), key=last_news, reverse=True)
            if limit is not None:
                mine = mine[:max(0, int(limit))]
            return [{"key": e["key"], "source": e["source"], "made": e.get("made"), "state": e["state"], "outcome": e.get("outcome"),
                     "close": e.get("close"), "closed": _utc((e.get("closed") or {}).get("at")), "firing": firing_of(e),
                     "since": dict(e.get("since") or {}), "ended": dict(e.get("ended") or {}), "seen": _utc(e.get("seen")),
                     "at": _utc(e.get("at")), "spells": int(e.get("spells") or 1)} for e in mine]

    # ---- the tick's side

    def pending(self, business: str, now: float) -> dict:
        """For the tick: the tickets handed over with no final outcome yet
        (a `recorded` one again, with its line's key), the closes it has to
        carry out on tickets it filed, the keys of the filed tickets whose
        incident is still open (`open`), and how severe what fires in each
        is now (`levels`)."""
        with self._lock:
            self._sweep(now)
            self._release(business, now)
            mine = list(self._items.get(business, {}).values())
        tickets = [{"key": e["key"], "source": e["source"], "subject": e["subject"], "delivery": e["delivery"], "start": e["start"],
                    "ticket": e["ticket"], **({"made": e["made"]} if e["made"] else {})}
                   for e in sorted(mine, key=lambda e: e["at"]) if e["state"] == "pending" and e["outcome"] in (None, "recorded")]
        closes = [{"key": e["key"], "made": e["made"], "ref": e["ref"], "outcome": e["outcome"]}
                  for e in sorted(mine, key=lambda e: e["at"]) if e["closed"] is not None and e["close"] is None and e["outcome"] in FINAL]
        waiting = sum(1 for e in mine if e["state"] == "waiting")
        # The filed tickets whose incident is still open: only those count as harm happening now (scripts/agentlib/workorder.py).
        # One nothing said fires for a day is not among them, whatever the entry still says (`silent`).
        still = sorted(e["made"] for e in mine if e["made"] and e["closed"] is None and e["state"] != "dropped" and not silent(e, now))
        # And how severe what fires in each is now (a lab alert's group that keeps its names): a critical
        # alert that cleared while a warning fires is no longer harm (scripts/agentlib/planner.py `alarm_level`).
        levels = {e["made"]: severity_now(e) for e in mine if e["made"] in still and e.get("firing") and severity_now(e)}
        # The filed tickets left out of `open`, and why, for the tick's line about them (a ticket the
        # broker keeps no entry for, gone after a week without news, is the tick's to call missing).
        # `kept`: why the watch left a silent one open (relay.py `_watch_one`), so the lead decides it.
        left_out = {e["made"]: {"why": "silent", "at": _utc(last_news(e)), **({"kept": e["watch"]["kept"]} if (e.get("watch") or {}).get("kept") else {})}
                    if silent(e, now) else {"why": "dropped" if e["state"] == "dropped" else "closed",
                                **({"at": _utc((e["closed"] or {}).get("at"))} if e["closed"] and _utc((e["closed"] or {}).get("at")) else {})}
                    for e in mine if e["made"] and e["made"] not in still}
        return {"schema": 1, "tickets": tickets, "closes": closes, "waiting": waiting, "open": still, "levels": levels,
                "left_out": left_out, "known": self._known.get(business, True)}

    def record(self, business: str, results: list, now: float) -> list:
        """The tick's word on each ticket. Returns the entries it changed
        (each with what changed: `outcome` or `closed`), for the record."""
        changed = []
        with self._lock:
            mine = self._items.get(business, {})
            for result in results:
                entry = mine.get(result["key"])
                if entry is None:
                    continue
                if "closed" in result:
                    if entry["close"] is None and entry["closed"] is not None:
                        entry["close"] = result["closed"]
                        entry["state"] = "closed"
                        changed.append(dict(entry, change="closed"))
                    continue
                if entry["outcome"] in FINAL or (entry["outcome"] == "recorded" and result["outcome"] == "recorded"):
                    continue
                entry.update(outcome=result["outcome"], rule=result["rule"], ref=result["ref"], url=result["url"], made=result["made"] or entry["made"])
                was_filed(entry)
                changed.append(dict(entry, change="outcome"))
        return changed

    # ---- direct acts (directacts.py), planned on the incident's ticket

    def set_direct(self, business: str, key: str, plan: dict) -> None:
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is not None and entry.get("direct") is None:
                entry["direct"] = dict(plan, state="due")

    def direct_due(self, business: str, now: float) -> list:
        """Planned acts whose time came: each returned once, marked running.
        One whose alert closed meanwhile is returned marked `closed`."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                plan = entry.get("direct")
                if not plan or plan.get("state") != "due" or plan.get("due", 0) > now:
                    continue
                plan["state"] = "running"
                out.append(dict(entry, closed_first=entry["closed"] is not None))
        return out

    def direct_done(self, business: str, key: str, result: dict, now: float) -> None:
        """What the act did; the ticket, if the tick has not taken it yet,
        says so, so the ghost carries on from there."""
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None or not entry.get("direct"):
                return
            entry["direct"].update(state=result["result"], reason=result.get("reason") or "", at=now)
            if result.get("undo_at"):
                entry["direct"]["undo_at"] = result["undo_at"]
            if entry["outcome"] is None:
                verb = entry["direct"]["verb"].replace("_", " ")
                said = (f" The lab already acted: {result.get('did') or verb}. Check that it holds and fix the cause."
                        if result["result"] == "done" else f" The lab did not {verb} by itself: {result.get('reason') or result['result']}.")
                entry["ticket"] = dict(entry["ticket"], why=(entry["ticket"].get("why", "") + said)[:1000])

    def restore_due(self, business: str, now: float) -> list:
        """Snoozed alert policies whose time is up: each returned once."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                plan = entry.get("direct")
                if plan and plan.get("undo_at") and not plan.get("restored") and plan["undo_at"] <= now:
                    plan["restored"] = "running"
                    out.append(dict(entry))
        return out

    def restored(self, business: str, key: str, result: dict) -> None:
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is not None and entry.get("direct"):
                # A restore that failed is tried again next pass, at most until the entry is swept.
                entry["direct"]["restored"] = result["result"] if result["result"] == "done" else None
                if result["result"] != "done":
                    entry["direct"]["undo_at"] = entry["direct"]["undo_at"] + 600

    # ---- regrouping (one ticket per group of lab alerts)

    def regroup(self, business: str, source_name: str, group_of, subject_of, skip, now: float, fold=None) -> list:
        """Fold the source's tickets that have not reached the tick into one per
        group: `group_of(entry)` gives an entry's group or None (not regrouped),
        `subject_of(group)` the group's subject, `skip(group)` True when the
        group is not this business's at all, `fold(kept, entry)` (optional)
        merges what a folded ticket said into the kept one (its alert names,
        its facts; `entry` None for a ticket moved alone). Returns (entry, "dropped" | "moved") for each changed,
        oldest kept. Tickets the tick took (written down, or decided) are
        never touched."""
        changed = []
        with self._lock:
            mine = self._items.get(business, {})
            for entry in sorted((e for e in mine.values() if e["source"] == source_name), key=lambda e: e["at"]):
                if (entry["state"] not in ("waiting", "pending") or entry["outcome"] is not None or entry["made"] is not None
                        or entry["closed"] is not None or entry["key"] not in mine):
                    continue
                group = group_of(entry)
                if group is None:
                    continue
                if skip(group):
                    entry["state"] = "dropped"
                    changed.append((dict(entry), "dropped"))
                    continue
                subject = subject_of(group)
                if subject == entry["subject"]:
                    continue
                key = ticket_key(source_name, subject)
                kept = mine.get(key)
                if kept is not None:
                    kept["alerts"] += entry["alerts"]
                    if fold is not None:
                        fold(kept, entry)
                    entry["state"] = "dropped"
                    changed.append((dict(entry), "dropped"))
                    continue
                del mine[entry["key"]]
                moved = dict(entry, key=key, subject=subject)
                if fold is not None:
                    fold(moved, None)
                mine[key] = moved
                changed.append((dict(moved), "moved"))
            if changed:
                self._release(business, now)
        return changed

    def full_once(self, business: str, source_name: str, now: float) -> bool:
        """True the first time in an hour a source finds the list full: one
        line to the founders, not one per alert that did not fit."""
        with self._lock:
            told = self._full.setdefault(business, {})
            if now - told.get(source_name, -HOUR) < HOUR:
                return False
            told[source_name] = now
            return True

    # ---- escalation

    def overdue(self, business: str, now: float) -> list:
        """Tickets not started and not closed within their source's
        `escalate_after`: each returned once, marked escalated."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                if entry["escalated"] or entry["closed"] is not None or entry["outcome"] == "started" or entry["state"] == "dropped":
                    continue
                if entry.get("filed_is_enough") is True and entry["outcome"] == "proposed":
                    continue
                if now - entry["at"] >= entry["escalate_after"]:
                    entry["escalated"] = True
                    out.append(dict(entry))
        return out

    def businesses(self) -> list:
        with self._lock:
            return sorted(self._items)

    # ---- keeping

    def _sweep(self, now: float) -> None:
        for business in list(self._items):
            self._items[business] = {k: e for k, e in self._items[business].items() if now - last_news(e) < KEEP_SECONDS}

    def snapshot(self, now: float) -> dict:
        """What survives a restart (state.py): the entries, built by code
        from allowlisted facts; no outsider's words, no credential."""
        with self._lock:
            self._sweep(now)
            out = {b: {k: dict(e) for k, e in items.items()} for b, items in self._items.items() if items}
            for business, over in self._over.items():
                if over:
                    out.setdefault(business, {})[_OVER] = [[key, name, at] for (key, name), at in over.items()]
            return out

    def restore(self, data: dict, now: float) -> int:
        count = 0
        if not isinstance(data, dict):
            return 0
        kept, over = {}, {}
        for business, items in data.items():
            if not isinstance(business, str) or not isinstance(items, dict):
                continue
            told = items.get(_OVER)
            for row in told[-MAX_KEPT:] if isinstance(told, list) else ():
                if isinstance(row, list) and len(row) == 3 and all(isinstance(v, str) for v in row) and _KEY_RE.fullmatch(row[0]):
                    over.setdefault(business, {})[(row[0], row[1])] = row[2]
            for key, entry in [(k, e) for k, e in items.items() if k != _OVER][:MAX_KEPT]:
                if (not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(entry, dict) or entry.get("key") != key
                        or not isinstance(entry.get("at"), (int, float))
                        or now - last_news(entry) >= KEEP_SECONDS
                        or not isinstance(entry.get("ticket"), dict) or entry.get("state") not in ("waiting", "pending", "dropped", "closed")):
                    continue
                was_filed(entry)            # one from before 2026-12-27
                kept.setdefault(business, {})[key] = entry
                count += 1
        with self._lock:
            self._items.update(kept)
            self._over.update(over)
        return count
