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

from agentlib import brokerclient, config, prompts, runtime  # noqa: E402

# What the broker sends at most, and what the plan step reads at most
# (scripts/plan.py MAX_LEAD_FILE_BYTES).
MAX_PENDING_BYTES = 1024 * 1024
# What the broker takes for results (broker.py MAX_LEAD_RESULTS_BYTES).
MAX_RESULTS_BYTES = 16384
MAX_RESULTS = 40
OUTCOMES = ("start", "propose", "never", "filed")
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
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"requests": requests, **({"lead": lead} if lead else {}), **({"basis": basis} if basis else {}),
                   **({"accounts": accounts} if accounts is not None else {}), **({"holds": holds} if holds is not None else {})},
                  out, ensure_ascii=True, separators=(",", ":"))
    said = "".join(f" Account {h['account']} is held at its limit until {h['until']}." for h in holds or [])
    return (f"{len(requests)} request(s) of the lead are waiting; the plan decides them by policy.yml." + said + desk_fetch(broker, path)
            + events_fetch(broker, path))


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
    ok = status == 200 and isinstance(data, dict) and data.get("schema") == 1
    tickets, closes = (data.get("tickets"), data.get("closes")) if ok else (None, None)
    if not isinstance(tickets, list) or not isinstance(closes, list):
        return f" The alerts' tickets were not read (the broker answered {status})."
    handle = os.open(os.path.join(os.path.dirname(beside), EVENTS_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"tickets": tickets, "closes": closes}, out, ensure_ascii=True, separators=(",", ":"))
    said = []
    if tickets:
        said.append(f"{len(tickets)} alert ticket(s)")
    if closes:
        said.append(f"{len(closes)} closed incident(s)")
    return f" {' and '.join(said)} from the event bus are waiting." if said else ""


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
            if outcome == "filed" and not (isinstance(item.get("tracker_key"), str) and _KEY.match(item["tracker_key"])):
                continue
            found[request_id] = {"request_id": request_id, "outcome": outcome, "rule": rule, "repo": repo, "issue": issue,
                                 **({"tracker_key": item["tracker_key"]} if outcome == "filed" else {})}
    return list(found.values())[:MAX_RESULTS]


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
        if result["outcome"] != "filed":
            out.append(result)
        elif key in refs:
            out.append({**result, "ref": refs[key]})
    return out


def _read(path: str) -> dict:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(8 * 1024 * 1024 + 1)
    except (FileNotFoundError, IsADirectoryError):
        return {}
    except OSError as error:
        raise NotDone(f"{os.path.basename(path)} could not be read ({type(error).__name__})") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise NotDone(f"{os.path.basename(path)} is not JSON") from None
    return data if isinstance(data, dict) else {}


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
    desk = desk_report(broker, plan) + events_report(broker, plan) + holds_report(broker, plan)
    results = _with_refs(_results(plan, _read(results_path)), _read(os.path.join(os.path.dirname(results_path), "tracker-results.json")))
    if not results:
        return "No request of the lead was decided this tick: nothing to report." + desk
    body = json.dumps({"results": results}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(body) > MAX_RESULTS_BYTES:
        raise NotDone("the outcomes are larger than the broker takes; the requests stay pending and are answered by the next tick")
    status, _data = _call(broker, "POST", "/v1/lead/results", _identity(broker), body)
    if status != 200:
        raise _refused(status, "the requests stay pending and the next tick answers them from the Lead ledger")
    return f"What became of {len(results)} request(s) of the lead was left with the account broker." + desk


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        if arguments[:1] == ["fetch"] and len(arguments) == 2:
            print(fetch(arguments[1]))
        elif arguments[:1] == ["report"] and len(arguments) == 3:
            print(report(arguments[1], arguments[2]))
        else:
            print("usage: lead_tick.py fetch FILE | lead_tick.py report PLAN RESULTS")
    except BaseException as error:  # noqa: BLE001  (nothing here may fail the tick, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        print(f"::warning::the lead's requests: {prompts.one_line(words, 500)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
