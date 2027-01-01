#!/usr/bin/env python3
"""The tick's two steps for the lead, when `accounts.source` is `broker`
(docs/lead.md):

    python3 scripts/lead_tick.py fetch "$RUNNER_TEMP/lead.json"
    python3 scripts/lead_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/lead-results.json"

`fetch`, before the plan: asks the account broker for the start requests the
lead left there (`GET /v1/lead/pending` on its main port) and leaves them in
a file for the plan step (`scripts/plan.py --lead`). Nothing in the file is
trusted: the planner checks each request's shape and decides it by
policy.yml.

`report`, after the status feed: tells the broker what became of each
request (`POST /v1/lead/results`): the answers the plan gave without an
action (requests decided by an earlier tick) and what act.py did. The
broker then drops those requests from its pending list, and the lead reads
the outcomes from its own port. A request nobody reported stays pending and
is decided again by the next tick; the Lead ledger keeps that from filing
anything twice.

The Claude accounts' holds (docs/accounts.md, "Held for every business that
shares it"): `fetch` also keeps the broker's `holds` (the business's accounts
held at their limit) in the lead's file, for the plan to bench; `report` also
sends the plan's limit reports (`POST /v1/holds`), which the broker holds for
every business that shares the account.

The owner's tickets (docs/lead.md, "Filed at once"): `fetch` leaves
policy.yml's `tracker_items` with the broker (`POST /v1/lead/ticket-rule`),
which files a ticket they ask for by it as they ask.

Both prove what they are the way the status feed's mirror does: an identity
token GitHub signs for this job, made out to the broker (its audience is the
broker's address), which the broker pins to the tick's workflow file on the
default branch, in the `agents` environment (docs/security.md). Neither
holds a GitHub token of any kind.

Neither ever fails the tick: whatever goes wrong is one warning on the run
and the script exits 0. In particular a broker from before the lead (it has
no such routes: 404, or 413 for a body over its old limit) costs one
warning per tick and changes nothing else.

With `accounts.source: github-secrets` there is no broker: both do nothing,
quietly, and policy.yml is read by nothing. The two steps are not in that
form of tick.yml at all (scripts/account_source.py).

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, filingreceipt, forgeruns, forgestarts, policy as policies, projects, prompts, runtime, systemwork, trackeritems, whole  # noqa: E402

# What the broker sends at most, and what the plan step reads at most
# (scripts/plan.py MAX_LEAD_FILE_BYTES).
MAX_PENDING_BYTES = 1024 * 1024
# What the broker takes for results (broker.py MAX_LEAD_RESULTS_BYTES).
MAX_RESULTS_BYTES = 16384
MAX_RESULTS = 40
OUTCOMES = ("start", "propose", "never", "filed")
JOINED = "tracker_items.joined"      # `filed` of a request that is an open ticket already: its `ref` is that ticket's
_KEY = re.compile(r"^lead/[0-9a-f]{32}$")
_REF = re.compile(r"^[A-Z0-9]{1,12}-[1-9][0-9]{0,8}$")
_ID = re.compile(r"^[0-9a-f]{32}$")
_RULE = re.compile(r"^[a-z0-9._-]{1,60}$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{0,100}$")
# A broker from before the lead: no route (404), or a body over its old
# 1024-byte limit refused by size before the path is looked at (413).
OLDER_BROKER = (404, 405, 413)


class NotDone(Exception):
    """Why the step did nothing. The message is for the run's log; it never
    holds a token."""


def _broker(cfg) -> str:
    """The broker's address, or '' when there is none to talk to."""
    if cfg.accounts_source != "broker":
        return ""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    here, expected = runtime.env("GITHUB_REPOSITORY"), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    return broker


def _identity(broker: str) -> str:
    """This job's identity token, made out to the broker's own address (the
    broker accepts no other audience, and nothing else accepts this one)."""
    try:
        return brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None


def _call(broker: str, method: str, path: str, identity: str, body: bytes | None = None, max_bytes: int = brokerclient.MAX_ANSWER_BYTES) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {identity}", "Accept": "application/json", "User-Agent": "agent-lead-tick"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(f"{broker}{path}", data=body, method=method, headers=headers)
    try:
        return brokerclient.answer(request, max_bytes)
    except OSError as error:
        raise NotDone(f"the account broker at {broker} did not answer ({type(error).__name__})") from None


def _refused(status: int, what: str) -> NotDone:
    if status in OLDER_BROKER:
        return NotDone(f"the account broker in the lab is older than this workflow: it has no routes for the lead yet (it answered {status}). "
                       f"Nothing else changes: {what}. This warning ends when the lab pins a broker image built after the lead was merged (docs/setup.md)")
    reasons = {
        403: "the account broker refused this job's identity (it takes the lead's routes only from the tick's job; its log has the reason)",
        400: "the account broker did not take the request",
        503: "the account broker cannot verify identity tokens right now (GitHub's signing keys were out of its reach)",
    }
    return NotDone(f"{reasons.get(status, f'the account broker answered {status}')}; {what}")


# ------------------------------------------------------------------ fetch

def fetch(path: str) -> str:
    """Leave the pending requests in `path`. Returns one sentence."""
    cfg = config.load()
    broker = _broker(cfg)
    if not broker:
        return "There is no account broker to ask (accounts.source or AGENT_BROKER_URL): the lead's requests are not fetched."
    if not path:
        raise NotDone("no file was named")
    status, data = _call(broker, "GET", "/v1/lead/pending", _identity(broker), max_bytes=MAX_PENDING_BYTES)
    if status != 200:
        raise _refused(status, "no request of the lead is decided this tick")
    requests = data.get("requests")
    if data.get("schema") != 1 or not isinstance(requests, list):
        raise NotDone("the account broker's answer was not a list of the lead's requests; none is decided this tick")
    lead = lead_heard(data.get("lead"))
    basis = basis_calls(data.get("basis"))
    # The Claude accounts the broker holds a token for (the Claude pool; docs/accounts.md): the plan counts by them.
    held = data.get("accounts")
    accounts = sorted({n for n in held if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 99}) if isinstance(held, list) else None
    # The accounts held at their limit, by any business that shares them (docs/accounts.md): the plan benches them.
    holds = account_holds(data.get("holds"))
    # Each account's own usage as Anthropic said it (broker/planusage.py): the plan prefers it to the ledger's readings.
    usage, unread = plan_usage(data.get("usage")), plan_unread(data.get("usage_unread"))
    # The ChatGPT plan's own reading, from the gateway before the tick (control#5496): the plan prefers it to the ledger's.
    gpt = gpt_plan_usage(data.get("gpt_usage"))
    # The other businesses' runs on the Claude subscriptions it shares (broker holds.py `Spends`): the plan counts them in flight.
    shared = shared_starts(data.get("shared"))
    # The other companies' tickets waiting for a free place, summed (research 1.4, "Company shares"); None from an older broker.
    ready = others_ready(data.get("others_ready"))
    # The founder questions open in the session store, as the broker counted them (the tick's line on them).
    questions = founder_questions(data.get("founder_questions"))
    # The requests that expired undecided at the broker in the last day (the shift doctor's `unfiled_tickets`).
    expired = lead_expired(data.get("expired"))
    # How many wait at the broker, how many it served this tick, and how long the oldest has waited (`queue`).
    queue = lead_queue(data.get("queue"))
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"requests": requests, **({"lead": lead} if lead else {}), **({"basis": basis} if basis else {}),
                   **({"accounts": accounts} if accounts is not None else {}), **({"holds": holds} if holds is not None else {}),
                   **({"usage": usage} if usage is not None else {}), **({"gpt_usage": gpt} if gpt is not None else {}),
                   **({"shared": shared} if shared else {}),
                   **({"others_ready": ready} if ready is not None else {}),
                   **({"founder_questions": questions} if questions is not None else {}), **({"expired": expired} if expired else {}),
                   **({"queue": queue} if queue is not None else {})},
                  out, ensure_ascii=True, separators=(",", ":"))
    said = "".join(f" Account {h['account']} is held at its limit until {h['until']}." for h in holds or [])
    said += usage_said(usage, unread) + gpt_said(gpt)
    # Founder questions' posts the broker's answer had no room for: each named, never silent (served next tick).
    for key in posts_left(data.get("posts_left")):
        print(f"Founder question not posted on {key}: the broker's answer had no room for it this tick; it is served next tick.")
    backlog = (f"{len(requests)} of {queue['pending']} request(s) of the lead served this tick, the oldest waiting "
               f"{queue['oldest_age_seconds'] // 60} min" if queue is not None else f"{len(requests)} request(s) of the lead are waiting")
    return (f"{backlog}; the plan decides them by policy.yml." + said + desk_fetch(broker, path)
            + events_fetch(broker, path) + meet_fetch(broker, path) + system_fetch(cfg, broker, path) + ticket_rule(cfg, broker))


def _people(cfg, kind: str) -> dict:
    """Every name `trackeritems.assignee_for` knows a person by, to what it
    answers for it: that person's display name in the tracker."""
    found: dict[str, str] = {}
    for login, names in sorted(cfg.people.items()):
        for name in (login, *(str(value) for key, value in names.items() if key != "role")):
            found.setdefault(name.casefold(), names.get(kind, ""))
    return {name: shown for name, shown in found.items() if name and shown}


# The most tickets the broker counts to (broker/ticketsnow.py `_count`): a policy with no limit is sent as this many, and a
# tick files what comes after them.
AT_ONCE_MOST = 1000


def ticket_rule(cfg, broker: str) -> str:
    """policy.yml's `tracker_items`, to the broker, which files a ticket the
    owner asks for by it as they ask (docs/lead.md, "Filed at once"), instead
    of when a tick has run. Sent by every tick that fetches, one that yields
    too; the broker drops it after an hour, so a stopped tick stops this.
    Off, no tracker, or a policy that does not load: nothing is filed at once."""
    where = trackeritems.target(cfg)
    try:
        policy = policies.load()
    except (OSError, ValueError):
        policy = None
    rule: dict = {"schema": 1, "tracker": ""}
    if where is not None and policy is not None and policy.tracker_enabled:
        rule = {"schema": 1, "tracker": where[0], "project": where[1], "per_intake": min(policy.tracker_per_intake, AT_ONCE_MOST), "per_day": min(policy.tracker_per_day, AT_ONCE_MOST),
                "provenance": sorted(set(policy.tracker_provenance) - set(policies.PROPOSE_ONLY) - set(policies.CHANNEL_PROPOSALS)),
                # `none` in policy.yml: no such day. The broker wants one all the same.
                "review_by": policy.review_by.isoformat() if policy.review_by else "2099-12-31", "people": _people(cfg, where[0])}
    try:
        status, _data = _call(broker, "POST", "/v1/lead/ticket-rule", _identity(broker), json.dumps(rule, separators=(",", ":")).encode("ascii"))
    except NotDone as error:
        return f" The rule for the owner's tickets was not left with the broker ({error}); they wait for a tick."
    if status in OLDER_BROKER or status == 200:
        return ""
    return f" The rule for the owner's tickets was not left with the broker (it answered {status}); they wait for a tick."


_POST_KEY = re.compile(r"^(?:plane|linear)/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


_EXPIRED_ID = re.compile(r"^[0-9a-f]{32}$")
_EXPIRED_AT = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")


def lead_expired(value) -> list:
    """The lead's requests that expired undecided at the broker in the last
    day (`expired`: request_id, kind, title, at), each of its shape, at most
    30; [] from an older broker. Title text is the lead's: kept short."""
    out = []
    for item in value[:30] if isinstance(value, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("request_id"), str) and _EXPIRED_ID.match(item["request_id"])
                and isinstance(item.get("at"), str) and _EXPIRED_AT.match(item["at"])):
            out.append({"request_id": item["request_id"], "kind": str(item.get("kind") or "")[:20],
                        "title": " ".join(str(item.get("title") or "").split())[:120], "at": item["at"]})
    return out


def lead_queue(value) -> dict | None:
    """The broker's `queue` ({pending, served, oldest_age_seconds}), held to
    that shape; None from a broker from before it."""
    if not isinstance(value, dict):
        return None
    out = {}
    for name in ("pending", "served", "oldest_age_seconds"):
        number = value.get(name)
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < 10 ** 8:
            return None
        out[name] = number
    # The request ids the broker remembers and its most (a broker from before them says neither).
    for name in ("seen", "seen_most"):
        number = value.get(name)
        if not isinstance(number, bool) and isinstance(number, int) and 0 <= number < 10 ** 8:
            out[name] = number
    return out


def posts_left(value) -> list:
    """The keys of the founder questions' posts the broker had no room for
    this tick (`posts_left`), each of its shape; [] from an older broker."""
    return [key for key in value[:1000] if isinstance(key, str) and _POST_KEY.match(key)] if isinstance(value, list) else []


def founder_questions(value) -> dict | None:
    """The founder questions open in the session store ({open: n}; the
    broker reads the store's count, the same questions the lead posts on
    their items), held to that shape; None from a broker from before it or
    one that could not read the store."""
    if not isinstance(value, dict) or set(value) != {"open"}:
        return None
    count = value["open"]
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count < 10 ** 6:
        return None
    return {"open": count}


_WINDOWS = ("five_hour", "seven_day")


def plan_usage(value) -> list | None:
    """The broker's readings of its Claude accounts' own usage, from
    Anthropic ([{account, window, utilization, resets_at, read_at}],
    broker/planusage.py), each held to that shape (others left out); None
    from a broker from before it or with its reader off. The ChatGPT plan
    is not among them: it comes as `gpt_usage` (`gpt_plan_usage`)."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:200]:
        if (isinstance(item, dict) and set(item) == {"account", "window", "utilization", "resets_at", "read_at"}
                and isinstance(item["account"], int) and not isinstance(item["account"], bool) and 1 <= item["account"] <= 99
                and item["window"] in _WINDOWS and isinstance(item["utilization"], (int, float)) and not isinstance(item["utilization"], bool)
                and 0 <= item["utilization"] <= 1 and all(isinstance(item[k], str) and _STAMP.match(item[k]) for k in ("resets_at", "read_at"))):
            out.append({k: item[k] for k in ("account", "window", "utilization", "resets_at", "read_at")})
    return out


def others_ready(value) -> int | None:
    """The broker's `others_ready` ([{count, at}]) summed; None for anything else."""
    if not isinstance(value, list):
        return None
    counts = [i["count"] for i in value[:50] if isinstance(i, dict) and isinstance(i.get("count"), int) and not isinstance(i["count"], bool)
              and 0 <= i["count"] <= 10000 and isinstance(i.get("at"), str) and _STAMP.match(i["at"])]
    return sum(counts)


def ready_report(broker: str, plan: dict) -> str:
    """How many of this company's tickets wait for a free place (the plan's
    `ready_waiting`), to the broker, for the other companies' shares (research
    1.4). A broker from before it (404) is told nothing; never a failure."""
    count = (plan or {}).get("ready_waiting")
    if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= 10000:
        return ""
    status, _data = _call(broker, "POST", "/v1/lead/ready", _identity(broker), json.dumps({"schema": 1, "ready": count}, separators=(",", ":")).encode("ascii"))
    if status in OLDER_BROKER or status == 200:
        return ""
    return f" The count of tickets waiting was not left with the broker (it answered {status}); the next tick sends it."


def shared_starts(value) -> list | None:
    """The other businesses' runs on this business's Claude accounts'
    subscriptions, as the broker saw them handed their tokens ([{account,
    at}], broker holds.py `Spends`), each held to that shape (others left
    out); None from a broker from before them or with none to say."""
    if not isinstance(value, list):
        return None
    return [{"account": i["account"], "at": i["at"]} for i in value[:200]
            if isinstance(i, dict) and set(i) == {"account", "at"} and isinstance(i["account"], int) and not isinstance(i["account"], bool)
            and 1 <= i["account"] <= 99 and isinstance(i["at"], str) and _STAMP.match(i["at"])]


def plan_unread(value) -> list:
    """The accounts the broker could not read ([{account, why, status}]), for the tick's line."""
    if not isinstance(value, list):
        return []
    return [{"account": i["account"], "why": i["why"], "status": i["status"]} for i in value[:99]
            if isinstance(i, dict) and isinstance(i.get("account"), int) and not isinstance(i.get("account"), bool) and 1 <= i["account"] <= 99
            and i.get("why") in ("not_read_yet", "refused", "scope", "not_usage", "unreachable", "ping_refused", "ping_no_headers", "ping_unreachable")
            and isinstance(i.get("status"), int)
            and not isinstance(i.get("status"), bool)]


def gpt_plan_usage(value) -> list | None:
    """The broker's reading of the ChatGPT plan ([{window, utilization,
    resets_at, read_at}], from the gateway's answer headers before the tick;
    control#5496), each held to that shape (others left out); None from a
    broker from before it or with its reader off. It is kept apart from
    `usage`, which holds the Claude accounts alone (1 to 99)."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:4]:
        if (isinstance(item, dict) and set(item) == {"window", "utilization", "resets_at", "read_at"} and item["window"] in _WINDOWS
                and isinstance(item["utilization"], (int, float)) and not isinstance(item["utilization"], bool) and 0 <= item["utilization"] <= 1
                and all(isinstance(item[k], str) and _STAMP.match(item[k]) for k in ("resets_at", "read_at"))):
            out.append({k: item[k] for k in ("window", "utilization", "resets_at", "read_at")})
    return out


def gpt_said(gpt: list | None) -> str:
    """The tick's words on the ChatGPT plan's own reading: its week, when read."""
    return "".join(f" The ChatGPT plan is at {round(g['utilization'] * 100)}% of its week (the gateway's reading; resets {g['resets_at']})."
                   for g in gpt or () if g["window"] == "seven_day")


def usage_said(usage: list | None, unread: list) -> str:
    """The tick's words on the accounts' own readings: each week read, and
    each account Anthropic would not give a reading for, and why."""
    if usage is None:
        return ""
    weeks = sorted((u["account"], u["utilization"], u["resets_at"]) for u in usage if u["window"] == "seven_day")
    said = "".join(f" Account {a} is at {round(used * 100)}% of its week (Anthropic's reading; resets {resets})." for a, used, resets in weeks)
    words = {"scope": "its token may not read usage (a sign-in token made for inference alone)", "refused": "Anthropic refused the read",
             "not_usage": "Anthropic's answer was not a usage reading", "unreachable": "Anthropic did not answer", "not_read_yet": "not read yet",
             # Its usage ping (broker/planusage.py `ping_usage`), for a token the usage read refuses.
             "ping_refused": "Anthropic refused its usage ping", "ping_no_headers": "its usage ping's answer carried no usage headers",
             "ping_unreachable": "its usage ping got no answer"}
    said += "".join(f" Account {u['account']}'s own usage was not read: {words[u['why']]}"
                    + (f" ({u['status']})" if u["status"] else "") + "; the plan uses the ledger's readings." for u in unread)
    return said


def account_holds(value) -> list | None:
    """The broker's holds on this business's Claude accounts ([{account,
    until}]), each held to that shape (others left out); None from a broker
    from before holds."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:99]:
        if (isinstance(item, dict) and set(item) == {"account", "until"} and isinstance(item["account"], int) and not isinstance(item["account"], bool)
                and 1 <= item["account"] <= 99 and isinstance(item["until"], str) and _STAMP.match(item["until"])):
            out.append({"account": item["account"], "until": item["until"]})
    return out


_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")


def lead_heard(value) -> dict | None:
    """When the business's lead last read its feed, and since when the
    broker runs ({heard_at: stamp or None, since: stamp}), held to that
    shape; None from a broker from before it (the plan then waits for the
    size check as before)."""
    if not isinstance(value, dict) or set(value) != {"heard_at", "since"}:
        return None
    heard, since = value["heard_at"], value["since"]
    if not (heard is None or (isinstance(heard, str) and _STAMP.match(heard))) or not (isinstance(since, str) and _STAMP.match(since)):
        return None
    return {"heard_at": heard, "since": since}


def basis_calls(value) -> dict | None:
    """The GitHub calls the lead's basis made since the broker began
    ({calls, since}; docs/lead.md, "Answering a ghost"), held to that shape;
    None from a broker from before it."""
    if not isinstance(value, dict) or set(value) != {"calls", "since"}:
        return None
    calls, since = value["calls"], value["since"]
    if isinstance(calls, bool) or not isinstance(calls, int) or not 0 <= calls < 10 ** 9 or not (isinstance(since, str) and _STAMP.match(since)):
        return None
    return {"calls": calls, "since": since}


DESK_FILE = "desk-tickets.json"


def desk_fetch(broker: str, beside: str) -> str:
    """VECTOR's desk's tickets while the call is on (broker/desktickets.py),
    left in `desk-tickets.json` beside the lead's file. A broker from before
    them (404) leaves none, said in a few words; never a failure."""
    status, data = _call(broker, "POST", "/v1/desk/tickets", _identity(broker), b"{}", max_bytes=MAX_PENDING_BYTES)
    if status in OLDER_BROKER:
        return " (The broker keeps no desk tickets yet.)"
    tickets = data.get("tickets") if status == 200 and isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(tickets, list):
        return f" The desk's tickets were not read (the broker answered {status})."
    handle = os.open(os.path.join(os.path.dirname(beside), DESK_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"tickets": tickets}, out, ensure_ascii=True, separators=(",", ":"))
    return f" {len(tickets)} ticket(s) from VECTOR's desk are waiting." if tickets else ""


def desk_report(broker: str, plan: dict) -> str:
    """What became of the desk's tickets (the plan's `desk_results`), to the
    broker, which shows it on the desk's screen."""
    results = []
    for item in (plan or {}).get("desk_results") or []:
        if isinstance(item, dict) and isinstance(item.get("key"), str) and item.get("outcome") in ("recorded", "started", "proposed", "never"):
            results.append({k: item[k] for k in ("key", "outcome", "rule", "ref", "url", "made") if item.get(k) is not None})
    if not results:
        return ""
    status, _data = _call(broker, "POST", "/v1/desk/results", _identity(broker), json.dumps({"results": results[:40]}, separators=(",", ":")).encode("ascii"))
    return (f" What became of {len(results)} desk ticket(s) was left with the broker." if status == 200
            else f" The desk's tickets were not answered (the broker answered {status}); the next tick answers them.")


EVENTS_FILE = "events-tickets.json"


def events_fetch(broker: str, beside: str) -> str:
    """The event bus's tickets for alerts and the closes of their incidents
    (broker/eventtickets.py; docs/events.md), left in `events-tickets.json`
    beside the lead's file. A broker from before them (404) leaves none,
    said in a few words; never a failure."""
    status, data = _call(broker, "POST", "/v1/events/tickets", _identity(broker), b"{}", max_bytes=MAX_PENDING_BYTES)
    if status in OLDER_BROKER:
        return " (The broker keeps no alert tickets yet.)"
    path = os.path.join(os.path.dirname(beside), EVENTS_FILE)
    ok = status == 200 and isinstance(data, dict) and data.get("schema") == 1
    tickets, closes = (data.get("tickets"), data.get("closes")) if ok else (None, None)
    if not isinstance(tickets, list) or not isinstance(closes, list):
        # Not read isn't "no run read anything private" (planner `private_reading`): said, and no public ticket is filed this tick.
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w", encoding="ascii") as out:
            out.write('{"tickets":[],"closes":[],"private_reads":null}')
        return f" The alerts' tickets were not read (the broker answered {status})."
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        levels = data.get("levels")
        levels = {k: v for k, v in levels.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(levels, dict) else None
        # Why each filed ticket is left out of `open` (closed at, dropped), and whether the broker knows yet what fires.
        left = data.get("left_out")
        left = {k: {f: str(v.get(f))[:40] for f in ("why", "at") if isinstance(v.get(f), str)}
                for k, v in left.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(left, dict) else None
        json.dump({"tickets": tickets, "closes": closes, **({"open": data["open"]} if isinstance(data.get("open"), list) else {}),
                   **({"levels": levels} if levels is not None else {}), **({"left_out": left} if left is not None else {}),
                   **({"known": data["known"]} if isinstance(data.get("known"), bool) else {}),
                   # The runs that were given the lab's words or the company's; absent from a broker from before it.
                   **({"private_reads": data["private_reads"]} if isinstance(data.get("private_reads"), dict) else {})}, out, ensure_ascii=True, separators=(",", ":"))
    said = []
    if tickets:
        said.append(f"{len(tickets)} alert ticket(s)")
    if closes:
        said.append(f"{len(closes)} closed incident(s)")
    unknown = " The broker has not yet read what fires since it started: its alert tickets wait for the next tick." if data.get("known") is False else ""
    return (f" {' and '.join(said)} from the event bus are waiting." if said else "") + unknown


def events_report(broker: str, plan: dict) -> str:
    """What became of the alerts' tickets and of their incidents' closes
    (the plan's `event_results`), to the broker, which records each in the
    session store with the alert it came from."""
    results = []
    for item in (plan or {}).get("event_results") or []:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            continue
        if item.get("closed") in ("closed", "noted"):
            results.append({k: item[k] for k in ("key", "closed", "ref") if item.get(k) is not None})
        elif item.get("outcome") in ("recorded", "started", "proposed", "never"):
            results.append({k: item[k] for k in ("key", "outcome", "rule", "ref", "url", "made") if item.get(k) is not None})
    if not results:
        return ""
    status, _data = _call(broker, "POST", "/v1/events/results", _identity(broker), json.dumps({"results": results[:40]}, separators=(",", ":")).encode("ascii"))
    return (f" What became of {len(results)} alert ticket(s) was left with the broker." if status == 200
            else f" The alerts' tickets were not answered (the broker answered {status}); the next tick answers them.")


def forge_fetch(cfg, beside: str, shadow: bool = False) -> str:
    """What the lab's forge runs of ours, and which kinds' workflows are there
    (agentlib/forgestarts.py), left beside the lead's file for the plan. Only
    while business.yml `forge_runs` names a repository. What the lab didn't
    say is left out, and the plan holds what depends on it for a tick.
    `shadow`: the work the broker keeps isn't asked for, since that route can
    let some go too, and a shadow is refused it (broker/ticks.py)."""
    if not cfg.forge_runs:
        return ""
    broker = _broker(cfg)
    path = os.path.join(os.path.dirname(beside), forgestarts.FILE)
    if os.path.lexists(path):
        os.remove(path)                # never an earlier tick's
    if not broker:
        return "There is no account broker to ask what runs on the lab's forge: what starts there waits."
    identity = lambda: _identity(broker)
    chains, why = forgestarts.told(broker, identity)
    said = {"chains": chains, "why": why}
    if said["chains"] is not None:
        wanted = sorted({kind for kinds in cfg.forge_runs.values() for kind in kinds})
        said["files"] = {kind: forgestarts.has_file(broker, identity, cfg.org, cfg.control_repo, forgestarts.workflow_file(kind)) for kind in wanted}
        if any("work" in kinds and name.lower() == cfg.control_repo.lower() for name, kinds in cfg.forge_runs.items()):
            said["files"][forgestarts.WORK_OPENS] = forgestarts.has_file(broker, identity, cfg.org, cfg.control_repo, forgestarts.WORK_OPENS)
        if any(chain["state"] == "open" for chain in said["chains"]):
            # Which of them wait for a runner (agentlib/forgeruns.py). None: not said, and none does.
            said["steps"] = forgeruns.read(broker, identity, cfg.org, cfg.control_repo)
        said["keeps"] = [] if shadow else forgestarts.keeps(broker, identity)
    text, much = forgestarts.fits(said, forgestarts.MAX_SHOW_BYTES)
    if much:
        why, said = much, {"chains": None, "why": much}
        text = json.dumps(said)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        out.write(text)
    if said["chains"] is None:
        return f"The lab did not say what runs on its forge: {why}. No work, review or scheduled job starts there this tick."
    return f"{sum(1 for chain in said['chains'] if chain['state'] == 'open')} run(s) of ours are going on the lab's forge."


MEET_FILE = "meet-calls.json"
_MEET_RECORD = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_MEET_DATE = re.compile(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$")


def filed_fetch(beside: str) -> str:
    """On the lab forge, the scheduled runs of the last two days as the broker
    tells their chains, each with what its last step says it filed
    (agentlib/filingreceipt.py): left beside the lead's file for the plan,
    which looks for each and says what is missing. Not read: no file, and the
    plan says that."""
    if not brokerclient.on_forge():
        return ""
    path = os.path.join(os.path.dirname(beside), filingreceipt.FILE)
    if os.path.lexists(path):
        os.remove(path)                # never an earlier tick's
    broker = _broker(config.load())
    if not broker:
        return ""
    chains, why = forgestarts.shown(broker, lambda: _identity(broker), 48, "schedule")
    text, why = forgestarts.fits({"chains": chains}, filingreceipt.MAX_FILE_BYTES) if chains is not None else ("", why)
    if why:
        raise NotDone(f"what the scheduled runs filed could not be read ({why}); the next tick checks it")
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        out.write(text)
    return f"{len(chains)} scheduled run(s) of the last two days say what they filed."


def meet_fetch(broker: str, beside: str) -> str:
    """The calls Meet has written up that no wrap-up has started for
    (broker/meetcalls.py; docs/meetings.md, "Every call, once"), left in
    `meet-calls.json` beside the lead's file: record, account, local date
    and parts, never a word. A broker from before them leaves none."""
    status, data = _call(broker, "POST", "/v1/meet/calls", _identity(broker), b"{}", max_bytes=MAX_PENDING_BYTES)
    if status in OLDER_BROKER:
        return ""
    calls = data.get("calls") if status == 200 and isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(calls, list):
        return f" The calls Meet wrote up were not read (the broker answered {status})."
    kept = [{"record": c["record"], "date": c["date"], "account": str(c.get("account") or "default")[:31],
             "parts": [p for p in c.get("parts") or [] if p in ("notes", "transcript")]}
            for c in calls[:40] if isinstance(c, dict) and isinstance(c.get("record"), str) and _MEET_RECORD.match(c["record"])
            and isinstance(c.get("date"), str) and _MEET_DATE.match(c["date"])]
    handle = os.open(os.path.join(os.path.dirname(beside), MEET_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"calls": kept}, out, ensure_ascii=True, separators=(",", ":"))
    return f" {len(kept)} call(s) Meet wrote up are waiting for their wrap-up." if kept else ""


def meet_report(broker: str, plan: dict) -> str:
    """Which calls the plan started a wrap-up for (`meet_results`), so the
    broker hands each over once."""
    results = [{"record": r["record"], "outcome": r["outcome"]} for r in (plan or {}).get("meet_results") or []
               if isinstance(r, dict) and isinstance(r.get("record"), str) and _MEET_RECORD.match(r["record"]) and r.get("outcome") in ("started", "skipped", "waiting")]
    if not results:
        return ""
    status, _data = _call(broker, "POST", "/v1/meet/results", _identity(broker), json.dumps({"results": results[:40]}, separators=(",", ":")).encode("ascii"))
    return (f" The wrap-up was started for {len(results)} call(s); the broker was told." if status == 200
            else f" The calls' wrap-up was not told to the broker (it answered {status}); the next tick tells it.")


SYSTEM_FILE = "system-reports.json"


def system_fetch(cfg, broker: str, beside: str) -> str:
    """At the agent system's home (business.yml `system_work.home`): the peer
    companies' reports about the system that the broker read from their
    brokers (broker/systemreports.py; docs/meetings.md, "Complaints about the
    system"), left in `system-reports.json` beside the lead's file for the
    plan. Elsewhere nothing is asked. A broker from before them leaves none."""
    if not cfg.system_work.home:
        return ""
    status, data = _call(broker, "GET", "/v1/system/pending", _identity(broker), max_bytes=MAX_PENDING_BYTES)
    if status in OLDER_BROKER:
        return ""
    reports = data.get("reports") if status == 200 and isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(reports, list):
        return f" The other companies' reports about the system were not read (the broker answered {status})."
    kept = [r for r in reports if isinstance(r, dict) and isinstance(r.get("business"), str)
            and systemwork.checked_report({k: r.get(k) for k in ("identity", "title", "text", "link")}) is not None]
    handle = os.open(os.path.join(os.path.dirname(beside), SYSTEM_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"reports": [{k: r[k] for k in ("business", "identity", "title", "text", "link")} for r in kept]}, out, ensure_ascii=True,
                  separators=(",", ":"))
    return f" {len(kept)} report(s) about the system from the other companies' calls." if kept else ""


def system_report(cfg, broker: str, plan: dict) -> str:
    """Elsewhere: this company's wrap-ups' reports about the agent system
    (the plan's `system_reports`), to its broker, which keeps them for the
    home's broker to read. Each is keyed by the call and its line, so one
    sent every tick is one report. A broker from before them is told nothing;
    never a failure."""
    if cfg.system_work.home:
        return ""
    reports = [r for r in (systemwork.checked_report(r) for r in (plan or {}).get("system_reports") or []) if r]
    if not reports:
        return ""
    left = 0
    for part in whole.batches(reports, systemwork.MAX_REPORTS, systemwork.MAX_CALL_BYTES):
        status, _data = _call(broker, "POST", "/v1/system/reports", _identity(broker),
                              json.dumps({"schema": 1, "reports": part}, separators=(",", ":"), ensure_ascii=True).encode("ascii"))
        if status in OLDER_BROKER:
            return " (The broker keeps no reports about the system yet.)"
        if status != 200:
            return (f" {len(reports) - left} of {len(reports)} reports about the system were not left with the broker (it answered {status}); "
                    "the next tick sends them.")
        left += len(part)
    return f" {len(reports)} report(s) about the agent system left with the broker for its home."


# ----------------------------------------------------------------- report

def _results(*documents) -> list[dict]:
    """Each request's outcome once, later documents winning, each field of
    its kind. Anything else is left out."""
    found: dict[str, dict] = {}
    for document in documents:
        for item in (document or {}).get("lead_results") or (document or {}).get("results") or []:
            if not isinstance(item, dict):
                continue
            request_id, outcome, rule, repo, issue = (item.get(key) for key in ("request_id", "outcome", "rule", "repo", "issue"))
            if (not isinstance(request_id, str) or not _ID.match(request_id) or outcome not in OUTCOMES or not isinstance(rule, str) or not _RULE.match(rule)
                    or not isinstance(repo, str) or not _REPO.match(repo) or isinstance(issue, bool) or not isinstance(issue, int) or not 0 <= issue < 10**9):
                continue
            # A request that is an open ticket already (the planner's `tracker_items.joined`) names it itself; one being created is known by its key.
            joined = rule == JOINED and isinstance(item.get("ref"), str) and bool(_REF.match(item["ref"]))
            if outcome == "filed" and not joined and not (isinstance(item.get("tracker_key"), str) and _KEY.match(item["tracker_key"])):
                continue
            found[request_id] = {"request_id": request_id, "outcome": outcome, "rule": rule, "repo": repo, "issue": issue,
                                 **({} if outcome != "filed" else {"ref": item["ref"]} if joined else {"tracker_key": item["tracker_key"]})}
    return list(found.values())


def _with_refs(results: list[dict], tracker_results: dict) -> list[dict]:
    """A tracker item the lead asked for is answered `filed` with its
    reference (`ACME-12`), which the step that created it left in
    `tracker-results.json`. One without a reference yet (the tracker did not
    take it this tick) is not answered: it stays pending, and the next tick
    sends the item again and answers then."""
    refs = {}
    for entry in tracker_results.get("results") or []:
        if (isinstance(entry, dict) and entry.get("result") in ("created", "present") and isinstance(entry.get("key"), str)
                and isinstance(entry.get("ref"), str) and _REF.match(entry["ref"])):
            refs[entry["key"]] = entry["ref"]
    out = []
    for result in results:
        key = result.pop("tracker_key", None)
        if result["outcome"] != "filed" or "ref" in result:
            out.append(result)
        elif key in refs:
            out.append({**result, "ref": refs[key]})
    return out


def _read(path: str) -> dict:
    """A file an earlier step of this tick wrote, read whole: a cut one is no JSON, and nothing in it is told. On 2026-12-23 the plan
    grew past the 8 MiB read here, and from 18:56 PT the Lead, the trackers and VECTOR heard of nothing those ticks did."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except (FileNotFoundError, IsADirectoryError):
        return {}
    except OSError as error:
        raise NotDone(f"{os.path.basename(path)} could not be read ({type(error).__name__})") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise NotDone(f"{os.path.basename(path)} is not JSON") from None
    return data if isinstance(data, dict) else {}


def homes_report(path: str | None = None) -> str:
    """Where projects.yml says each repository lives, to the broker, which
    gives a run its repository at that place alone and has no checkout to
    read it from (broker/homes.py; docs/security.md, "Where a repository
    lives"). At the tick's start, before anything it starts asks the broker.
    A projects.yml that does not load is said too, as not known: the broker
    must not go on with a list that may be wrong."""
    cfg = config.load()
    broker = _broker(cfg)
    if not broker:
        return "There is no account broker to tell where the repositories live."
    try:
        found, trouble = projects.load_homes(path).projects, ""
        homes = {p.name: p.home for p in found}
    except projects.ProjectsError as error:
        found, homes, trouble = (), None, str(error)
    said = {"schema": 1, "homes": homes}
    if cfg.open_web is True and homes is not None:
        # Which are public: a run that clones one keeps its whole allowance on the open web (broker/egress.py `_read`).
        # Not for `trial`: a broker from before this refuses a key it doesn't know.
        said["public"] = [p.name for p in found if p.public]
    body = json.dumps(said, separators=(",", ":")).encode("ascii")
    status, _data = _call(broker, "POST", "/v1/homes", _identity(broker), body)
    if trouble:
        raise NotDone(f"projects.yml does not load ({trouble}): until it does, no run is given a repository of a business that has told the broker where they live")
    if status in OLDER_BROKER and "forge" not in homes.values():
        return "The account broker is older than this workflow and is not told where the repositories live yet; none has moved."
    if status != 200:
        raise NotDone(f"the account broker did not take where the repositories live (it answered {status}); a repository that moved is not given to a run until it does")
    moved = sorted(name for name, home in homes.items() if home == "forge")
    return f"The account broker knows where {len(homes)} repositories live" + (f"; on the lab's forge: {', '.join(moved)}." if moved else "; all on GitHub.")


def holds_report(broker: str, plan: dict) -> str:
    """This business's limit reports that still count (the plan's
    `accounts.reports`), to the broker, which holds each account for every
    business that shares it until its reset (docs/accounts.md, "When an
    account hits its limit"). The whole list each tick, an empty one too: it
    replaces the last, so a line deleted from the Accounts issue lifts its
    hold. A broker from before holds (404) is told nothing; never a failure."""
    accounts = (plan or {}).get("accounts")
    reports = accounts.get("reports") if isinstance(accounts, dict) else None
    if not isinstance(reports, list):
        return ""
    holds = []
    for item in reports[:99]:
        if (isinstance(item, dict) and set(item) == {"account", "until", "at", "by", "run"} and isinstance(item["account"], int)
                and not isinstance(item["account"], bool) and 1 <= item["account"] <= 99 and all(isinstance(item[k], str) and _STAMP.match(item[k]) for k in ("until", "at"))
                and item["by"] in ("work", "schedule", "review") and isinstance(item["run"], int) and not isinstance(item["run"], bool) and 0 < item["run"] < 10 ** 15):
            holds.append(item)
    status, _data = _call(broker, "POST", "/v1/holds", _identity(broker), json.dumps({"schema": 1, "holds": holds}, separators=(",", ":")).encode("ascii"))
    if status in OLDER_BROKER:
        return " (The broker keeps no holds on accounts yet.)"
    if status != 200:
        return f" The accounts' limits were not left with the broker (it answered {status}); the next tick sends them."
    return f" {len(holds)} account limit(s) left with the broker, for every business that shares the account." if holds else ""


def report(plan_path: str, results_path: str) -> str:
    cfg = config.load()
    broker = _broker(cfg)
    if not broker:
        return "There is no account broker to tell (accounts.source or AGENT_BROKER_URL)."
    # The tracker items' references, from the step after Act (beside the
    # lead's results in the runner's temporary folder).
    plan = _read(plan_path)
    desk = desk_report(broker, plan) + events_report(broker, plan) + holds_report(broker, plan) + ready_report(broker, plan) + meet_report(broker, plan) + system_report(cfg, broker, plan)
    results = _with_refs(_results(plan, _read(results_path)), _read(os.path.join(os.path.dirname(results_path), "tracker-results.json")))
    if not results:
        return "No request of the lead was decided this tick: nothing to report." + desk
    # In batches of what the broker takes at once: every outcome of the tick
    # is told (the founder questions' posts are not counted toward the
    # requests decided, so a tick may decide many more than MAX_RESULTS).
    for at in range(0, len(results), MAX_RESULTS):
        body = json.dumps({"results": results[at:at + MAX_RESULTS]}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(body) > MAX_RESULTS_BYTES:
            raise NotDone("the outcomes are larger than the broker takes; the requests stay pending and are answered by the next tick")
        status, _data = _call(broker, "POST", "/v1/lead/results", _identity(broker), body)
        if status != 200:
            raise _refused(status, "the requests stay pending and the next tick answers them from the Lead ledger")
    return f"What became of {len(results)} request(s) of the lead was left with the account broker." + desk


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    subject = {"homes": "where the repositories live", "runs": "what runs on the lab's forge"}.get(arguments[0] if arguments else "", "the lead's requests")
    try:
        if arguments[:1] == ["fetch"] and len(arguments) == 2:
            try:
                print(fetch(arguments[1]))
            finally:
                # The lead's part failing changes nothing here, nor the other way round.
                try:
                    said = forge_fetch(config.load(), arguments[1])
                    if said:
                        print(said)
                finally:
                    said = filed_fetch(arguments[1])
                    if said:
                        print(said)
        elif arguments[:1] == ["runs"] and len(arguments) == 2:      # tick-shadow.yml: what only reads
            for said in (forge_fetch(config.load(), arguments[1], shadow=True), filed_fetch(arguments[1])):
                if said:
                    print(said)
        elif arguments == ["homes"]:
            print(homes_report())
        elif arguments[:1] == ["report"] and len(arguments) == 3:
            print(report(arguments[1], arguments[2]))
        else:
            print("usage: lead_tick.py homes | lead_tick.py fetch FILE | lead_tick.py runs FILE | lead_tick.py report PLAN RESULTS")
    except BaseException as error:  # noqa: BLE001  (nothing here may fail the tick, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        print(f"::warning::{subject}: {prompts.one_line(words, 500)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
