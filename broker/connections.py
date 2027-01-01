"""A business's connections, as every surface shows them (docs/connections.md).

"Where do I connect my accounts for the agents, for each business?" This
module answers the first half, what is connected and how it stands, from
the one place that knows: the account broker, which holds every credential
of the business. Per business it builds the catalogue of everything the
agents can be connected to, connected or not:

  * Google Workspace (Calendar, Drive, Docs, Meet), and each account's
    mailbox when its sign-in included mail (from Google's own word on what
    the token was granted);
  * the tracker (Plane, Linear);
  * GitHub (the egress App a ghost reads private repositories with);
  * the model accounts (each Claude account; the lab's model gateway, which
    carries the local models and the ChatGPT subscription);
  * the business's own product tools (its admin system's reading client and
    every named connection, MCP or HTTP);
  * the budgets for making things, with the switches and the stop;
  * social and publishing accounts, a class a business adds later.

Each entry says, in plain words, connected as whom (when the lab knows),
since when, what it may do (read, write, act; outward or not), its last
successful use and its last refusal, or "not connected", "needs signing in
again", "expires soon". Never a value: nothing here opens a token file; a
credential's presence is what its desk already reports (credentials.py), and
the few non-secret facts read from files (the Google account's address and
when it was connected) must match a fixed shape or are left out.

The broker sends the catalogue to the session store itself (`Reporter`,
below), as one `connections.synced` event per business in the business's
standing session `connections:lab` (adapter `connections`), with its relay
writer token: every surface reads it from the store with the sign-in it
already has (GET /v1/connections). Not the tick: a business's tick lives in
its own control repository, and the broker is the source.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone

from notify import catalogue_rows as notify_rows  # beside this file

__all__ = ["catalogue", "parse_connections_config", "ConnectionsConfigError", "Reporter", "SYNC_TYPE", "ANCHOR", "ADAPTER"]

SYNC_TYPE = "connections.synced"
ANCHOR = "connections:lab"
ADAPTER = "connections"
REPORT_EVERY_SECONDS = 120.0
EXPIRING_DAYS = 14
# A last use is shown to the hour: a credential in use every minute would
# otherwise change the catalogue every minute.
LAST_OK_STEP = 3600
MAX_ENTRIES = 60

GROUPS = ("workspace", "mail", "tracker", "code", "models", "tools", "budgets", "social")
STATES = ("connected", "not_connected", "needs_signin", "refused", "expiring", "not_available", "on", "off", "stopped")
CONNECT = ("oauth", "token", "settings", "lab", "later")
# The reasons a service gives that mean a person must sign in again.
SIGN_IN_AGAIN = ("consent_needed", "not_signed_in", "token_refused", "scope_missing", "invalid_grant")

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
_MOMENT_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_BUSINESS_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")


class ConnectionsConfigError(ValueError):
    pass


def parse_connections_config(text: str, businesses) -> dict:
    """{business: {"accounts_from", "egress", "timer"}}, strictly. Facts the
    lab knows and the broker cannot see in its files: that a business's
    Claude accounts are another business's (read-only), its shells' egress
    mode (observe or enforce), and whether a timer pool runs its clock."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ConnectionsConfigError("the connections configuration is not JSON") from error
    if not isinstance(data, dict) or set(data) != {"businesses"} or not isinstance(data["businesses"], dict):
        raise ConnectionsConfigError("the connections configuration is {\"businesses\": {...}}")
    out = {}
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise ConnectionsConfigError(f"connections: {name} is not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"accounts_from", "egress", "timer"}:
            raise ConnectionsConfigError(f"connections.{name}: the keys are accounts_from, egress and timer")
        source = entry.get("accounts_from")
        if source is not None and (not isinstance(source, str) or not _BUSINESS_RE.fullmatch(source) or source == name):
            raise ConnectionsConfigError(f"connections.{name}.accounts_from names another business")
        if entry.get("egress") not in (None, "observe", "enforce"):
            raise ConnectionsConfigError(f"connections.{name}.egress is observe or enforce (its shells' egress proxy)")
        if not isinstance(entry.get("timer", False), bool):
            raise ConnectionsConfigError(f"connections.{name}.timer is true when a timer pool runs its clock")
        out[name] = {"accounts_from": source, "egress": entry.get("egress"), "timer": entry.get("timer")}
    return out


# ------------------------------------------------------------------ helpers

def _iso(moment: float | None) -> str | None:
    if moment is None:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The row's times (the store takes an RFC 3339 time in UTC, ending in `Z`,
# and refuses the whole report for any other: sessions/sessions.py `_value`).
TIME_FIELDS = ("since", "last_ok", "last_refused", "expires_at")
NESTED_TIME_FIELDS = (("budget", "period_end"), ("fleet", "heard_at"))


def _utc(value) -> str | None:
    """Any time as the store takes it, UTC to the second with `Z`: a local
    time with its offset (a budget's period ends at local midnight) is
    converted; a time with no offset, or anything else, is left out (null),
    never sent to be refused with the whole report."""
    if not isinstance(value, str) or not value:
        return None
    if _MOMENT_RE.fullmatch(value):
        return value
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _times_in_utc(row: dict) -> dict:
    for name in TIME_FIELDS:
        if row.get(name) is not None:
            row[name] = _utc(row[name])
    for outer, name in NESTED_TIME_FIELDS:
        if isinstance(row.get(outer), dict) and row[outer].get(name) is not None:
            row[outer][name] = _utc(row[outer][name])
    return row


def _moment(text: str | None) -> float | None:
    if not text or not _MOMENT_RE.fullmatch(text):
        return None
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _hour(text: str | None) -> str | None:
    """A last use, to the hour (see LAST_OK_STEP)."""
    moment = _moment(text)
    return _iso(moment - moment % LAST_OK_STEP) if moment is not None else None


def _small_file(path: str, pattern, limit: int = 256) -> str | None:
    """A non-secret fact beside a credential (an address, a time), only when
    it is exactly the expected shape; anything else is left out."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        return None
    if len(raw) > limit:
        return None
    try:
        value = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return value if pattern.fullmatch(value) else None


def _host(url: str) -> str | None:
    try:
        return urllib.parse.urlsplit(url).hostname or None
    except ValueError:
        return None


_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,'()&-]{0,39}")


def account_label(path: str) -> str:
    """A Claude account's label from its file (at most 64 bytes, one line of
    the shape the receiver takes), or '' when there is none."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(65)
    except OSError:
        return ""
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return ""
    return text if len(raw) <= 64 and _LABEL_RE.fullmatch(text) else ""


def entry(id_: str, group: str, name: str, provider: str, state: str, **more) -> dict:
    """One row of the catalogue, every key present (null when unknown)."""
    row = {"id": id_, "group": group, "name": name, "provider": provider, "state": state, "as_whom": None, "since": None, "may": [],
           "outward": False, "last_ok": None, "last_refused": None, "refused_reason": None, "expires_at": None, "detail": None, "needs": None,
           "connect": "lab", "host": None, "account": None, "borrowed_from": None, "customer_data": None, "budget": None, "switches": None,
           "acts": None, "queries": None}
    row.update(more)
    return row


def _held_words(admin, business: str, connection: str, words: str) -> str:
    """A connection's words, led by its held tools (tooldefs.py): a listed
    tool whose definition changed is never called until a person reviews it."""
    defs = getattr(admin, "tooldefs", None)
    if defs is None:
        return words
    try:
        held = defs.summary(business, connection)["held"]
    except Exception:  # noqa: BLE001 - the catalogue never fails on a record
        return words
    if not held:
        return words
    shown = ", ".join(held[:4]) + (f" and {len(held) - 4} more" if len(held) > 4 else "")
    return (f"Held until reviewed, its definition changed: {shown}. " + words)[:300]


def _state_of(item: dict | None, now: float) -> str:
    """The state of a credential from the broker's own book (credentials.py
    `describe`): missing, refused since its last good use, expiring soon, or
    connected."""
    if item is None or not item.get("present"):
        return "not_connected"
    refused, ok = _moment(item.get("last_refused")), _moment(item.get("last_ok"))
    if refused is not None and (ok is None or refused > ok):
        return "needs_signin" if (item.get("refused_reason") or "") in SIGN_IN_AGAIN else "refused"
    expires = _moment(item.get("expires_at"))
    if expires is not None and expires - now < EXPIRING_DAYS * 86400:
        return "expiring"
    return "connected"


def _from_item(item: dict | None, now: float) -> dict:
    if item is None:
        return {}
    return {"last_ok": _hour(item.get("last_ok")), "last_refused": item.get("last_refused"), "refused_reason": item.get("refused_reason"),
            "expires_at": item.get("expires_at"), "since": item.get("issued_at")}


# ------------------------------------------------------------------ the fleet row

FLEET_QUIET_SECONDS = 30 * 60      # a tick every ten minutes: three missed and more is quiet
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
MAX_REVIEW_WAITS = 20


def fleet_row(broker, business: str, facts: dict, now: float) -> dict:
    feeds = getattr(broker, "feeds", None)
    held = feeds.latest(business) if feeds is not None and hasattr(feeds, "latest") else None
    fleet = {"enabled": None, "heard_at": None, "driver": None, "timer": facts.get("timer"), "egress": facts.get("egress"), "engine": None}
    if held is None:
        return entry("fleet", "code", "The fleet", "github", "off", connect="settings", may=["act"], fleet=fleet,
                     detail="No tick has left its report here since the lab's broker started: the fleet may be switched off, or its clock stopped.",
                     needs="Switch the fleet on (AGENTS_ENABLED) and start its clock (the heartbeat), or wait for the next tick.")
    at, feed = held
    engine = (feed.get("engine") or {}).get("commit") if isinstance(feed.get("engine"), dict) else None
    fleet.update(enabled=feed.get("enabled") is True, heard_at=_iso(at),
                 driver=feed.get("driver") if feed.get("driver") in ("heartbeat", "schedule", "event") else None,
                 engine=engine if isinstance(engine, str) and _SHA_RE.fullmatch(engine) else None)
    # Reviews waiting for their reviewers' plan to reset (the feed's `review_waits`):
    # only when there are any, so a store from before the key still takes the row.
    waits = [{"repo": w["repo"], "issue": w["issue"], "until": w["until"]} for w in feed.get("review_waits") or []
             if isinstance(w, dict) and isinstance(w.get("repo"), str) and _REPO_RE.fullmatch(w["repo"]) and isinstance(w.get("issue"), int)
             and not isinstance(w.get("issue"), bool) and w["issue"] > 0 and isinstance(w.get("until"), str) and _MOMENT_RE.fullmatch(w["until"])]
    if waits:
        fleet["review_waits"] = waits[:MAX_REVIEW_WAITS]
    quiet = now - at > FLEET_QUIET_SECONDS
    state = "on" if fleet["enabled"] and not quiet else "off"
    if not fleet["enabled"]:
        detail = "Switched off: the tick runs nothing (AGENTS_ENABLED)."
    elif quiet:
        detail = "On, but no tick has been heard for over half an hour: its clock may have stopped."
    else:
        detail = ("Ticking: started by " + {"heartbeat": "its own clock", "schedule": "GitHub's schedule, which can be hours late",
                                              "event": "an event, its clock behind it"}.get(fleet["driver"] or "", "a person") + ".")
    return entry("fleet", "code", "The fleet", "github", state, connect="settings", may=["act"], fleet=fleet, last_ok=_iso(at - at % LAST_OK_STEP),
                 detail=detail, needs=None if state == "on" else "Switch the fleet on (AGENTS_ENABLED), or start its clock again (the heartbeat).")


# ------------------------------------------------------------------ the mail rows

MAIL_NEEDS = ("A founder signs in again with mail: `bromigos connect google --company {b} --mail` (and `--connection <name>` for a "
              "further account), allowing every permission, and says whose mail is customers'.")


def _sending(mail, business: str, account: str) -> tuple:
    """(outward, words) for a mailbox's send switch (docs/mail.md, "Sending")."""
    setting = mail.send_setting(business, account) if mail is not None and hasattr(mail, "send_setting") else {"mode": "drafts"}
    if setting["mode"] == "ask":
        return True, "sending: each send waits for a founder's Send"
    if setting["mode"] == "auto":
        rules = " and ".join(r.replace("_", " ") for r in setting.get("auto", []))
        return True, f"sending: by itself for {rules} (at most {setting.get('per_day')} a day), else a founder's Send"
    return False, "drafts only, never sends (a founder's `bromigos mail switch` sets ask or auto)"


def mail_rows(google, business: str, items: dict, now: float, cred_dir: str, mail=None) -> list:
    """The mailbox rows (docs/connections.md, "Mail"): one per Google account
    whose sign-in Google says included mail (`mail` for the default account,
    `mail.<name>` for another), from the scopes of the token the desk last
    minted for it (google_desk.py `mail_connected`), never from a stored
    field. Sending is the founder's switch per mailbox (`mail` desk's
    `send_setting`): `outward` when it is ask or auto. With no mailbox
    connected, one `mail` row says so, or that it is not known yet. Each row
    has exactly the keys of every other (`entry`): the store's allowlist
    refuses a new one."""
    if google is None:
        return [entry("mail", "mail", "Email", "google", "not_connected", connect="oauth", may=["read", "act"],
                      detail="Not connected: the agents cannot read the business's email. Mail comes with the Google sign-in, as an opt-in.",
                      needs="Connect Google Workspace first, then sign in with mail.")]
    rows, unknown = [], []
    for account in google.accounts(business) if hasattr(google, "accounts") else ["default"]:
        known = google.mail_connected(business, account) if hasattr(google, "mail_connected") else None
        if known is None:
            unknown.append(account)
        if not known:
            continue
        default = account == "default"
        item = items.get("google" if default else "google_" + account.replace("-", "_"))
        state = _state_of(item, now)
        folder = os.path.join(cred_dir, business if default else f"{business}@{account}")
        as_whom = _small_file(os.path.join(folder, "account"), _EMAIL_RE) if cred_dir else None
        connected_at = _small_file(os.path.join(folder, "connected_at"), _MOMENT_RE) if cred_dir else None
        marked = hasattr(google, "mail_marking") and google.mail_marking(business, account) is not None
        outward, sending = _sending(mail, business, account)
        rows.append(entry("mail" if default else f"mail.{account}", "mail", "Email" if default else f"Email ({account})", "google", state,
                          connect="oauth", may=["read", "act"], outward=outward, as_whom=as_whom, customer_data="marked" if marked else "not_marked",
                          detail=f"Email ({as_whom or account}): connected, read, organise and draft; {sending}."
                                 + ("" if marked else " Not read until a founder says whose mail is customers'."),
                          needs=None if state == "connected" and marked else
                          ("A founder signs in again with mail, saying whose mail is customers'." if state == "connected" else
                           "A founder signs in again as this account, with mail."),
                          **dict(_from_item(item, now), since=connected_at)))
    if rows:
        return rows
    if unknown:
        return [entry("mail", "mail", "Email", "google", "not_connected", connect="oauth", may=["read", "act"],
                      detail="Not known yet: the lab learns from Google whether a sign-in allowed mail when it next renews its access "
                             "(within a few minutes).", needs=None)]
    return [entry("mail", "mail", "Email", "google", "not_connected", connect="oauth", may=["read", "act"],
                  detail="Not connected: no Google sign-in of this business allowed mail, so the agents cannot read its email.",
                  needs=MAIL_NEEDS.format(b=business))]


# ------------------------------------------------------------------ the catalogue

def _named(words: str, names: list, most: int = 300) -> str:
    """`words`, then the names themselves (the capability card's, docs/
    capabilities.md), as many as fit in a row's detail; "and N more" for the rest."""
    out = words
    for number, name in enumerate(names):
        piece = (": " if number == 0 else ", ") + name
        if len(out) + len(piece) + len(f", and {len(names) - number - 1} more.") > most:
            return out + (f", and {len(names) - number} more." if number else ".")
        out += piece
    return out + "."


def catalogue(broker, business: str, config: dict | None = None) -> list:
    """Every connection the business has or can have, with its true state.
    `broker` is the running Broker (broker.py); nothing here calls a
    service: it reads what the desks already know."""
    now = broker.clock()
    facts = (config or {}).get(business) or {}
    items = {item["name"]: item for item in broker.credentials(business)}
    rows = []

    # -- Google Workspace, and mail
    google = getattr(broker, "google", None)
    site = getattr(google, "sites", {}).get(business) if google is not None else None
    cred_dir = (getattr(google, "cred_dir", "") or "") if site is not None else ""
    if site is None:
        rows.append(entry("google", "workspace", "Google Workspace", "google", "not_connected", connect="oauth", may=["read", "write", "act"],
                          detail="Calendar, Drive, Docs and Meet's notes.",
                          needs="Name the business's Google domain and what holds customers' material in the lab's settings, then a founder "
                                "presses Connect and signs in once."))
    else:
        # One row per account (docs/google.md, "Several accounts"): `google`
        # for the business's default account, `google.<name>` for another,
        # each with its own state, as whom, since, last use and marking.
        accounts = google.accounts(business) if hasattr(google, "accounts") else ["default"]
        for account in accounts:
            default = account == "default"
            item = items.get("google" if default else "google_" + account.replace("-", "_"))
            state = _state_of(item, now)
            folder = os.path.join(cred_dir, business if default else f"{business}@{account}")
            as_whom = _small_file(os.path.join(folder, "account"), _EMAIL_RE) if cred_dir else None
            connected_at = _small_file(os.path.join(folder, "connected_at"), _MOMENT_RE) if cred_dir else None
            own_mark = cred_dir and _small_file(os.path.join(folder, "customer_data"), re.compile(r"\{[ -~]{1,4000}\}"), 4096) is not None
            # The configuration's marking was given for the default account; another needs its own (google_desk.py `site_for`).
            marked = bool(own_mark) or (default and any(getattr(site, name, None) for name in
                                                        ("customer_folders", "customer_drives", "customer_labels", "customer_calendars")))
            use = google.use(business, account) if hasattr(google, "use") else "all"
            who = "every agent of the business" if use == "all" else "only the meeting agent (VECTOR's desk) and the call's notes"
            rows.append(entry("google" if default else f"google.{account}", "workspace", "Google Workspace" if default else f"Google Workspace ({account})",
                              "google", state, connect="oauth", may=["read", "write", "act"],
                              outward=bool(getattr(site, "outside", False)), as_whom=as_whom, customer_data="marked" if marked else "not_marked",
                              default=default, use=use,
                              detail=("Calendar, Drive, Docs and Meet's notes" if default else f"Calendar, Drive, Docs and Meet's notes; used by {who}")
                              + ("; sharing outside the business is on." if getattr(site, "outside", False)
                                 else "; nothing is shared outside the business while the outward switch is off."),
                              needs=None if state == "connected" else ("A founder presses Connect and signs in with the business's Google account."
                                                                       if default else f"A founder signs in again as this account ({account}), or removes it."),
                              **dict(_from_item(item, now), since=connected_at)))
    rows += mail_rows(google if site is not None else None, business, items, now, cred_dir, getattr(broker, "mail", None))
    # VECTOR's seat's sign-in with no password (seat_sso.py; docs/agent-seat-sso.md): a row when the
    # business has a seat. Its certificate's SHA-256 lets `bromigos desk sso` check Google holds the lab's.
    seat_sso = getattr(broker, "seat_sso", None)
    seat = seat_sso.seat(business) if seat_sso is not None else (getattr(site, "seat", "") if site is not None else "")
    if seat:
        info = seat_sso.info(business) if seat_sso is not None else {"sso": False, "why": "not_set_up"}
        item = items.get("seat_sso")
        state = (_state_of(item, now) if item is not None else "connected") if info.get("sso") else "not_connected"
        rows.append(entry("seat_sso", "workspace", "VECTOR's seat: sign-in with no password", "google", state, connect="lab", may=["act"],
                          as_whom=seat,
                          detail=(f"The lab signs {seat} in to Google by itself (single sign-on, {info.get('sign_in_url')}); certificate "
                                  f"SHA-256 {info['certificate_sha256'][:16]}." if info.get("sso") else
                                  f"The lab's sign-in key is made; certificate SHA-256 {info['certificate_sha256'][:16]}." if info.get("certificate_sha256")
                                  else None),
                          needs=None if info.get("sso") else
                          ("The lab makes the sign-in key (`bromigos company setup " + business + "`), then a founder sets up Google and records "
                           "its profile: `bromigos desk sso --company " + business + "`."),
                          **_from_item(item, now)))

    # -- the tracker
    plane = items.get("plane")
    if plane is not None or business in getattr(getattr(broker, "plane", None), "sites", {}):
        rows.append(entry("plane", "tracker", "Plane", "plane", _state_of(plane, now), connect="token", may=["read", "write"],
                          detail="The business's tickets in the lab's Plane: read, file and update.", **_from_item(plane, now)))
    ghosts = items.get("plane_ghosts")
    if ghosts is not None:
        rows.append(entry("plane_ghosts", "tracker", "Plane: the ghosts' own accounts", "plane", _state_of(ghosts, now), connect="lab",
                          may=["read", "write"], detail="Each ghost comments and moves tickets as itself.", **_from_item(ghosts, now)))
    linear = items.get("linear")
    if linear is not None:
        rows.append(entry("linear", "tracker", "Linear", "linear", _state_of(linear, now), connect="token", may=["read", "write"],
                          detail="The business's Linear workspace" + (", through its OAuth app, renewed by the lab." if linear.get("renews") == "auto"
                                                                       else "."), **_from_item(linear, now)))
    if plane is None and linear is None and business not in getattr(getattr(broker, "plane", None), "sites", {}):
        rows.append(entry("tracker", "tracker", "Tracker", "plane", "not_connected", connect="token", may=["read", "write"],
                          needs="Connect the business's Plane or Linear."))

    # -- GitHub
    egress = getattr(broker, "egress", None)
    app_dir = getattr(egress, "app_dir", "") if egress is not None else ""
    app = bool(app_dir) and all(os.path.isfile(os.path.join(app_dir, business, name))
                                for name in ("github_app_id", "github_app_installation_id", "github_app_private_key"))
    rows.append(entry("github", "code", "GitHub", "github", "connected" if app else "not_connected", connect="token", may=["read"],
                      detail="The ghosts' work runs in GitHub Actions with each run's own token. The egress App lets a ghost read the "
                             "business's private repositories from its shell" + (": installed." if app else ": not installed, so it reads only public code."),
                      needs=None if app else (f"A founder runs `bromigos connect github --company {business}`: two clicks on GitHub, Create and Install, "
                                             "and the lab keeps the App's id, key and installation.")))

    # -- the fleet itself: its switch and when the tick was last heard (the
    # feed the tick leaves here), what drives it, its timer pool, its
    # shells' egress mode and the engine its control repository carries
    rows.append(fleet_row(broker, business, facts, now))

    # -- the model accounts: the Claude pool every company shares (docs/accounts.md, "The Claude pool")
    source = facts.get("accounts_from")
    accounts_dir = os.path.join(getattr(broker, "accounts_dir", "") or "", business)
    for name in sorted((n for n in items if n.startswith("claude_")), key=lambda n: int(n.split("_", 1)[1]) if n.split("_", 1)[1].isdigit() else 0):
        item = items[name]
        number = name.split("_", 1)[1]
        # Its label (`bromigos connect claude --label`), a short name kept beside the token: who the account is, never a value.
        label = account_label(os.path.join(accounts_dir, f"{name}_label"))
        rows.append(entry(name, "models", f"Claude account {number}", "claude", _state_of(item, now), connect="token" if not source else "lab",
                          may=["act"], account=number, borrowed_from=source,
                          detail="A subscription of the Claude pool, which every company shares.",
                          **dict(_from_item(item, now), **({"as_whom": label} if label else {}))))
    if not any(n.startswith("claude_") for n in items):
        rows.append(entry("claude", "models", "Claude accounts", "claude", "not_connected", connect="token", may=["act"],
                          needs="A founder adds a subscription to the Claude pool: `bromigos connect claude`."))
    gateway = items.get("gateway_key")
    rows.append(entry("gateway_key", "models", "Lab model gateway", "litellm", _state_of(gateway, now), connect="lab", may=["act"],
                      detail="The lab's local models, and the ChatGPT subscription, through the lab's gateway.",
                      needs=None if gateway and gateway.get("present") else "The lab makes the business a gateway key.", **_from_item(gateway, now)))

    # -- the business's own tools
    admin = getattr(broker, "admin", None)
    admin_site = getattr(admin, "sites", {}).get(business) if admin is not None else None
    if admin_site is not None:
        creds = admin.credentials(business) is not None
        held = broker.book.held(business, "admin_client")
        item = {"present": creds, "last_ok": _iso(held.get("last_ok")) if held else None, "last_refused": _iso(held.get("last_refused")) if held else None,
                "refused_reason": held.get("reason") if held else None}
        rows.append(entry("admin", "tools", "Admin system", "mcp", _state_of(item, now), connect="token",
                          may=["read"] + (["write"] if admin_site.propose is not None else []), host=_host(admin_site.mcp_url),
                          queries=len(admin_site.queries),
                          detail=_held_words(admin, business, "", _named(f"Reads {len(admin_site.queries)} of the business's own numbers"
                                             + (" and proposes rules for a person to approve" if admin_site.propose is not None else ""),
                                             [q.name for q in admin_site.queries])),
                          **_from_item(item, now)))
        for connection, spec in sorted(admin_site.connections.items()):
            if spec.auth == "google":
                # A Google Analytics property (docs/admin.md, "Google Analytics"): no credential of its own; the
                # company's Google Cloud identity reads it, once the property lists its service account as a Viewer.
                reports = [q.name for q in admin_site.queries if q.connection == connection]
                ready = getattr(admin, "google_token", None) is not None and business in getattr(getattr(broker, "gcp", None), "sites", {})
                rows.append(entry(f"tool.{connection}", "tools", f"Google Analytics: {connection}", "google", "connected" if ready else "not_connected",
                                  connect="lab", may=["read"],
                                  detail=f"Property {spec.property}, read-only, {len(reports)} named report(s), rows of fewer than 3 people dropped.",
                                  needs=None if ready else (f"The lab connects the company's Google Cloud (`bromigos connect gcloud --company {business}`), "
                                                            "then a founder adds its service account as a Viewer of the property.")))
                continue
            names = ("token",) if spec.auth == "token" else ("client_id", "client_secret")
            present = admin.credentials(business, connection, names) is not None
            acts = [a for a in (admin_site.acts.acts.values() if admin_site.acts is not None else []) if a.connection == connection]
            # Read, write and act (docs/tools.md, "Read, write and act"): what its listed tools are.
            classes = {"read"} if any(q.connection == connection for q in admin_site.queries) or not acts else set()
            classes |= {getattr(a, "kind", "write") for a in acts}
            rows.append(entry(f"tool.{connection}", "tools", f"Product tool: {connection}", "mcp" if not spec.api_url else "http",
                              "connected" if present else "not_connected", connect="token",
                              may=[c for c in ("read", "write", "act") if c in classes], outward=any(a.outward for a in acts), acts=len(acts),
                              host=_host(spec.mcp_url or spec.api_url or admin_site.mcp_url),
                              detail=_held_words(admin, business, connection,
                                                 _named(f"{len(acts)} act(s) the agents may make through it; its switch is "
                                                        f"{admin_site.acts.connection_switch(connection)}", [a.name for a in acts])
                                                 if acts else "A second client of the business's own system.")))
    else:
        rows.append(entry("tools", "tools", "The business's own tools", "mcp", "not_connected", connect="token", may=["read", "act"],
                          detail="The business's product, over MCP or the API its command-line tool calls.",
                          needs="List the product's connection, its reads and its acts in the lab's settings, then store its token."))

    # -- budgets and switches
    acts = getattr(broker, "acts", None)
    acts_site = acts.site(business) if acts is not None else None
    if acts_site is None:
        rows.append(entry("switches", "budgets", "Making things", "lab", "off", connect="settings",
                          switches={"acts": "off", "outward": "off", "stop": False},
                          detail="No acts are listed, so the agents make nothing through the business's tools and spend nothing.",
                          needs="List the acts the agents may make, a budget for each connection, and turn the acts switch on."))
    else:
        stopped = acts.stopped(business)
        # Each act connection's own switch: an act runs only while the acts
        # switch and its connection's switch are both on. Said in the words
        # (and in each budget row's state): the store's row shape is unchanged.
        per_connection = {name: acts_site.connection_switch(name) for name in sorted({a.connection for a in acts_site.acts.values()})}
        on_names = [name for name, value in per_connection.items() if value == "on"]
        rows.append(entry("switches", "budgets", "Making things", "lab", "stopped" if stopped else ("on" if acts_site.switch else "off"),
                          connect="settings", switches={"acts": "on" if acts_site.switch else "off", "outward": "on" if acts_site.outward else "off",
                                                        "stop": stopped},
                          acts=len(acts_site.acts),
                          detail=("Everything is stopped." if stopped else
                                  f"{len(acts_site.acts)} act(s) listed; acts are {'on' if acts_site.switch else 'off'}"
                                  + (f" (on for {', '.join(on_names) if on_names else 'no connection'})"
                                     if acts_site.switch and acts_site.connections_on is not None else "")
                                  + f", outward acts {'on' if acts_site.outward else 'off'}.")))
        for total in acts.totals(business):
            budget = {k: (str(total.get(k)) if total.get(k) is not None else None) for k in ("budget", "spent", "reserved", "left")}
            spec = acts_site.budgets.get(total["connection"])
            budget.update(unit=total["unit"], period=total["period"], period_end=total.get("period_end"), acts=total.get("acts"),
                          unknown=total.get("unknown"), refused_24h=total.get("refused_24h"), held=len(total.get("held") or []),
                          per_act=str(spec.per_act / 100) if spec and spec.per_act else None,
                          per_run=str(spec.per_run / 100) if spec and spec.per_run else None)
            rows.append(entry(f"budget.{total['connection']}", "budgets", f"Budget: {total['connection']}", "lab",
                              "on" if total.get("switch") == "on" else "off", connect="settings", budget=budget,
                              detail=f"{total.get('spent')} of {total.get('budget')} {total['unit']} this {total['period']}; "
                                     f"this connection's switch is {total.get('connection_switch', 'on')}."))

    # -- the lab forge's ticket writes for moved repositories (forgewrites.py): off when the broker's
    # state file could not be read at its start. A `refused` code row, so the store makes it the
    # company's must-see alert on its own channel: the shift doctor's ticket about it would itself
    # be a forge write, which answers `no_state` meanwhile.
    done = getattr(broker, "forge_done", None)
    forge = getattr(getattr(broker, "egress", None), "forge", None)
    if done is not None and forge is not None and forge.on(business) and done.blind():
        until = datetime.fromtimestamp(done.blind_until, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append(entry("forge.tickets", "code", "Lab forge ticket writes", "forgejo", "refused", may=["write"],
                          refused_reason="state_unreadable",
                          detail=f"Off until {until}: the broker could not read its state file at its start, so no moved repository's "
                                 "ticket is written (each write answers no_state). Read the file it set aside, then restart the broker.",
                          needs="A restart of the broker that reads a readable state file."))

    # -- the founders' notices out to Slack or Discord (notify.py)
    rows += notify_rows(getattr(broker, "notify", None), business, entry)

    # -- social and publishing
    rows.append(entry("social", "social", "Social and publishing accounts", "social", "not_available", connect="later", may=["act"], outward=True,
                      detail="None yet. Posting runs only while the outward switch is on, under a budget.",
                      needs="Added as a product connection with its acts marked outward."))
    return [_times_in_utc(row) for row in rows[:MAX_ENTRIES]]


# Keys a store from before them refuses (`..._key_not_allowed:<key>`): the
# list is sent once more without them, so the Connections list never stops
# while the lab's store image catches up (as the tick's NEWER_KEYS).
NEWER_ENTRY_KEYS = ("default", "use", "fleet")


def older(event: dict) -> dict:
    """The event without the keys an older store refuses."""
    entries = [{k: v for k, v in e.items() if k not in NEWER_ENTRY_KEYS} for e in event["payload"]["entries"]]
    return dict(event, payload=dict(event["payload"], entries=entries))


def digest(entries: list) -> str:
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


# ------------------------------------------------------------------ the reporter

class Reporter:
    """Sends each business's catalogue to the session store every
    REPORT_EVERY_SECONDS, as the relay writer, one `connections.synced`
    event per business. The store keeps a list it already holds as
    `unchanged`; each batch still tells it the source is alive. Before
    each, the acts' status reads of jobs still counted at what was held
    (`settle_reads`); with a spend ledger and no store, it runs for those
    alone."""

    def __init__(self, broker, config: dict | None = None, every: float = REPORT_EVERY_SECONDS, timeout: float = 30.0):
        self.broker, self.config, self.every, self.timeout = broker, config or {}, every, timeout
        self._stop = threading.Event()

    def event(self, business: str) -> dict:
        # Whether each Google account's mailbox is connected is Google's word
        # on its token (google_desk.py `learn_scopes`): asked here, in the
        # reporter's own thread, for an account not known yet; the catalogue
        # itself calls nothing.
        google = getattr(self.broker, "google", None)
        if google is not None and hasattr(google, "learn_scopes"):
            google.learn_scopes(business)
        entries = catalogue(self.broker, business, self.config)
        now = self.broker.clock()
        stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return {"type": SYNC_TYPE, "session": {"anchor": ANCHOR, "kind": "connections", "title": "Connections"},
                "occurred_at": _iso(now), "actor": {"kind": "system", "id": "broker"},
                "source": {"adapter": ADAPTER, "key": f"connections/lab/{stamp}"}, "class": "index",
                "payload": {"pass": stamp, "entries": entries}}

    def send_once(self) -> dict:
        """{business: the store's receipt status, or the reason none came}."""
        relay = self.broker.sessions
        out = {}
        if not relay.url:
            return out
        for business in sorted(b.name for b in self.broker.settings.businesses):
            token = relay.token()
            if token is None:
                out[business] = "no_writer_token"
                continue
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json",
                       "Accept": "application/json", "User-Agent": "agent-broker"}
            event = self.event(business)
            word, reason = self._send(relay, headers, event)
            if word == "refused" and any(reason.endswith(f"_key_not_allowed:{key}") for key in NEWER_ENTRY_KEYS):
                word, reason = self._send(relay, headers, older(event))
                if word != "refused":
                    word = f"{word}:older_store"
            out[business] = f"refused:{reason}"[:80] if word == "refused" else word
        return out

    def _send(self, relay, headers: dict, event: dict) -> tuple:
        """(the store's receipt status, its reason when refused)."""
        body = json.dumps({"schema": 1, "events": [event]}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = relay.send(relay.url, headers, body, self.timeout)
        except Exception as error:   # noqa: BLE001 - a store that is away is a log line, never a crash
            return type(error).__name__[:40], ""
        word = f"http_{status}"
        if status in (200, 409):
            try:
                receipts = json.loads(raw).get("receipts") or []
                word = (receipts[0].get("status") if receipts and isinstance(receipts[0], dict) else word) or word
                if word == "refused":
                    return word, str(receipts[0].get("reason") or "")[:72]
            except (ValueError, AttributeError):
                word = "store_answer_not_json"
        return word, ""

    def settle_reads(self) -> list:
        """The acts' status reads of jobs counted at what was held (acts.py
        ActDesk.settle_reads), each pass before the totals are reported, so
        the store hears the settled count. One `settle_read` log line per
        business with a job due."""
        desk = getattr(self.broker, "acts", None)
        if desk is None or getattr(desk, "ledger", None) is None:
            return []
        try:
            lines = desk.settle_reads()
        except Exception as error:  # noqa: BLE001 - a bad read pass is a log line; the report still goes
            self.broker.log(time=_iso(time.time()), event="settle_read", result="error", reason=type(error).__name__[:40])
            return []
        for line in lines:
            self.broker.log(time=_iso(time.time()), event="settle_read", **line)
        return lines

    def _loop(self) -> None:
        last = None
        while True:
            self.settle_reads()
            result = self.send_once()
            if result != last and self.broker.sessions.url:
                self.broker.log(time=_iso(time.time()), event="connections", result="sent", stores=result)
                last = result
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="connections", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
