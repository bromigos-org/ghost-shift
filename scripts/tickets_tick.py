#!/usr/bin/env python3
"""The tick's two steps for each ticket source (docs/tickets.md): Plane
when business.yml has `tickets.plane`, Linear when it has `tickets.linear`,
and `accounts.source` is `broker`:

    python3 scripts/tickets_tick.py fetch "$RUNNER_TEMP"
    python3 scripts/tickets_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"

for every source, each with its own files there (`plane.json`, made by
`fetch`; `plane-results.json`, made by act.py; the same with `linear`), or
for one: `fetch plane FILE`, `report plane PLAN RESULTS`. `fetch`, before
the plan: asks the account
broker for the ready items of the configured projects or teams (`POST
/v1/<kind>/items` on its main port) and leaves them in a file for the plan
step (`scripts/plan.py --<kind>`). Nothing in the file is trusted: the
planner checks each item's shape and decides what becomes of it
(agentlib/trackers.py, agentlib/planner.py).

`report`, after the status feed: sends what the tick tells the tracker
(`POST /v1/<kind>/updates`): the updates the plan made (where each item's
issue stands, refusals) and the ones Act made (a ghost picked it up). Each
has a key; the tracker keeps each key once, and the broker skips the ones
it knows the tracker has, so sending one again costs nothing.

A tracker's token is with the broker and nowhere else: these steps never
see it. Both prove what they are the way the status feed's mirror does: an
identity token GitHub signs for this job, made out to the broker (its
audience is the broker's address), which the broker pins to the tick's
workflow file on the default branch, in the `agents` environment
(docs/security.md). Neither holds a GitHub token of any kind.

A third step, after Act, sends the items for the tracker (docs/tickets.md,
"Creating items"; agentlib/trackeritems.py):

    python3 scripts/tickets_tick.py create "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"

the items Act wrote down in the Tracker ledger this tick
(`tracker-create.json`) and the ones the plan sends again (`tracker_resend`
in plan.json), each once, to `POST /v1/<kind>/create`, ten at a time; what
became of each in `tracker-results.json`, for the steps after it.

None of them ever fails the tick: whatever goes wrong is one warning on the run
and the script exits 0. A broker without that tracker's routes (404 or 413)
costs one warning per tick and changes nothing else.

Without `tickets.<kind>`, or with `accounts.source: github-secrets` (there
are no such steps in that form of tick.yml), both do nothing, quietly.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import actrequests, brokerclient, config, ghosts as ghosts_mod, parking, policy as policies, prompts, runtime, trackers  # noqa: E402

# What the broker sends at most, and what the plan step reads at most
# (scripts/plan.py MAX_PLANE_FILE_BYTES).
MAX_ITEMS_BYTES = 4 * 1024 * 1024
GROOM_TEXTS = 300         # the broker's MAX_PLANE_BACKLOG_TEXTS (60 until 2 Dec 2026): how far the texts it reads move on each tick
# What the broker takes in one request (broker.py MAX_PLANE_UPDATES,
# MAX_PLANE_UPDATES_BYTES).
MAX_UPDATES = 20
MAX_UPDATES_BYTES = 131072
# The broker asks the tracker several times for one answer.
TIMEOUT_SECONDS = 90
OLDER_BROKER = (404, 405, 413)
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_REF = re.compile(r"ref:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")   # an item by its number (broker.py, the same form)


class NotDone(Exception):
    """Why the step did nothing. The message is for the run's log; it never
    holds a token."""


def _broker(cfg, source) -> str:
    """The broker's address, or '' when there is nothing to do."""
    if source.settings(cfg) is None or cfg.accounts_source != "broker":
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


def _call(broker: str, path: str, body: bytes, max_bytes: int) -> tuple[int, dict]:
    try:
        identity = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None
    headers = {"Authorization": f"Bearer {identity}", "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-tickets-tick"}
    request = urllib.request.Request(f"{broker}{path}", data=body, method="POST", headers=headers)
    try:
        return brokerclient.answer(request, max_bytes, timeout=TIMEOUT_SECONDS)
    except OSError as error:
        raise NotDone(f"the account broker at {broker} did not answer ({type(error).__name__})") from None


def _refused(source, status: int, what: str) -> NotDone:
    name = source.name
    if status in OLDER_BROKER:
        return NotDone(f"the account broker has no {name} for this business, or is older than this workflow (it answered {status}). Nothing else "
                       f"changes: {what}. This warning ends when the lab gives the broker {name}'s address and token and pins an image with the "
                       f"{name} routes (docs/{source.kind}.md)")
    reasons = {
        403: f"the account broker refused this job's identity (it takes the {name} routes only from the tick's job; its log has the reason)",
        400: "the account broker did not take the request",
        502: f"{name} did not answer the account broker as expected (its log has {name}'s answer code)",
        503: "the account broker cannot verify identity tokens right now (GitHub's signing keys were out of its reach)",
    }
    return NotDone(f"{reasons.get(status, f'the account broker answered {status}')}; {what}")


# ------------------------------------------------------------------ fetch

def fetch(source, path: str) -> str:
    cfg = config.load()
    broker, name = _broker(cfg, source), source.name
    if not broker:
        return f"No {name} to ask (tickets.{source.kind}, accounts.source or AGENT_BROKER_URL): no {name} item is fetched."
    if not path:
        raise NotDone("no file was named")
    settings = source.settings(cfg)
    try:
        loaded = policies.load() if source.kind == "plane" else None
    except (OSError, policies.PolicyError):
        loaded = None
    groom, keep = (loaded.groom, loaded.keep) if loaded is not None else (None, None)
    wanted = items_request(cfg, source, settings, groom, keep)
    body = json.dumps(wanted, separators=(",", ":")).encode("ascii")
    status, data = _call(broker, f"/v1/{source.kind}/items", body, MAX_ITEMS_BYTES)
    if status == 400 and set(wanted) != {"projects", "label"}:
        # A broker from before assignment takes the projects and the label
        # only: asked again so, the ready label still works.
        plain = json.dumps({"projects": wanted["projects"], "label": wanted["label"]}, separators=(",", ":")).encode("ascii")
        status, data = _call(broker, f"/v1/{source.kind}/items", plain, MAX_ITEMS_BYTES)
    if status != 200:
        raise _refused(source, status, f"no {name} item is taken this tick (what ghosts already took is still followed back)")
    if data.get("schema") != 1 or not isinstance(data.get("projects"), list):
        raise NotDone(f"the account broker's answer was not a list of {name}'s items; none is taken this tick")
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump(data, out, ensure_ascii=True, separators=(",", ":"))
    listed = [i for p in data["projects"] if isinstance(p, dict) for i in p.get("items") or [] if isinstance(i, dict)]
    # The broker marks an item it cannot tell yet (`waiting`: changed a moment ago, Plane's activity
    # log not caught up), so the count never says handed over for what may be nobody's hand-over.
    waiting = sum(1 for i in listed if i.get("waiting") is True)
    if waiting:
        return (f"{len(listed) - waiting} ready {name} item(s) handed over, {waiting} waiting for {name}'s activity log; "
                "the plan decides what becomes of them.")
    return f"{len(listed)} ready {name} item(s); the plan decides what becomes of them."


def items_request(cfg, source, settings, groom=None, keep=None) -> dict:
    """What `fetch` asks the broker for (broker.py
    `parse_plane_items_request`): the projects or teams and the ready label;
    for Plane, the ghosts' own accounts (business.yml `tickets.plane.ghosts`)
    and those an assignment to which hands an item over: the shared
    `ghosts` and each ghost that writes code (agentlib/ghosts.py `works`),
    never VECTOR or a ghost of another role; for Linear, `ghosts` (a
    delegation to the broker's app). With `proposals: intake`, the pending
    intake items' names too (the duplicate check of ghost-filed tickets).
    With policy.yml `groom` on (Plane; `groom`, the policy's), the backlog too (docs/lead.md,
    "Grooming the backlog"), its texts read from a place that moves on
    every tick (`offset`, from the run's number). With policy.yml `keep` on
    (Plane), the owner's cards and what closed lately too (docs/lead.md,
    "Keeping the cards true")."""
    body = {"projects": [p.identifier for p in settings.projects], "label": settings.ready_label}
    if source.kind == "linear":
        body["start"] = [trackers.SHARED]
        return body
    accounts = dict(settings.ghosts)
    if accounts:
        try:
            registry = ghosts_mod.load()
        except ghosts_mod.RegistryError:
            registry = None
        body["accounts"] = accounts
        body["start"] = sorted(g for g in accounts if g == trackers.SHARED or (registry is not None and registry.works(g)))
    if settings.proposals == "intake":
        body["intake"] = True
    if groom is not None or keep is not None:
        number = runtime.env("GITHUB_RUN_NUMBER")
        body["offset"] = (int(number) * GROOM_TEXTS) % 10**6 if number.isdigit() else 0
    if groom is not None:
        body["backlog"] = True
    if keep is not None:
        body["keep"] = True
    return body


# ----------------------------------------------------------------- report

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


def _updates(*lists) -> list[dict]:
    """Each update once (by item and key, the first one wins), in the shape
    the broker takes; anything else is left out. Act's come first: they say
    who made the item ready."""
    found, out = set(), []
    for updates in lists:
        for update in updates or []:
            # `intake` and `ref:<PROJ-n>`: a person's accept or decline from a
            # card (docs/sessions.md, "Choices"), as broker.py
            # `parse_plane_updates` takes them; left out here, no card's
            # choice ever reached the tracker.
            if not isinstance(update, dict) or set(update) - {"assignee", "as", "mention", "lane", "intake_copy", "intake", "repo", "done_when", "blocked_by"} != {"project", "item", "key", "text", "links", "state"}:
                continue
            item = update["item"]
            if not (isinstance(item, str) and (_UUID.match(item) or item.startswith("key:") or _REF.fullmatch(item)) and isinstance(update["key"], str)):
                continue
            if (update["item"], update["key"]) in found:
                continue
            found.add((update["item"], update["key"]))
            out.append(update)
    return out


def report(source, plan_path: str, results_path: str) -> str:
    cfg = config.load()
    broker, name = _broker(cfg, source), source.name
    if not broker:
        return f"No {name} to tell (tickets.{source.kind}, accounts.source or AGENT_BROKER_URL)."
    plan = _read(plan_path)
    updates = _updates(_read(results_path).get("updates"), plan.get(f"{source.kind}_updates"))
    if not updates:
        return f"Nothing to tell {name} this tick."
    posted = present = failed = 0
    # Updates to an item named by its creation key (`key:<key>`) go in their
    # own batches: a broker from before that form refuses the batch (400),
    # and that must not hold back the other updates.
    # So do the lead's decisions (`lane`, docs/lead.md "Triage"): a broker
    # from before them refuses that batch alone, and they wait for it.
    # Plane's blocked-by relations (docs/lead.md, "What a ticket waits on")
    # go in batches of their own too: a broker from before them refuses those
    # alone, and they wait for it.
    related = [u for u in updates if "blocked_by" in u and "lane" not in u]
    laned = [u for u in updates if "lane" in u]
    by_key = [u for u in updates if u["item"].startswith("key:") and "lane" not in u and "blocked_by" not in u]
    plain = [u for u in updates if not u["item"].startswith("key:") and "lane" not in u and "blocked_by" not in u]
    batches = [(plain[i:i + MAX_UPDATES], False) for i in range(0, len(plain), MAX_UPDATES)]
    batches += [(by_key[i:i + MAX_UPDATES], True) for i in range(0, len(by_key), MAX_UPDATES)]
    batches += [(laned[i:i + MAX_UPDATES], "lane") for i in range(0, len(laned), MAX_UPDATES)]
    batches += [(related[i:i + MAX_UPDATES], "relations") for i in range(0, len(related), MAX_UPDATES)]
    for batch, keyed in batches:
        body = json.dumps({"updates": batch}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(body) > MAX_UPDATES_BYTES:
            raise NotDone("the updates are larger than the broker takes; they are sent again by the next tick")
        status, data = _call(broker, f"/v1/{source.kind}/updates", body, brokerclient.MAX_ANSWER_BYTES)
        if status == 400 and keyed == "relations":
            print(f"::warning::the account broker does not take blocked-by relations yet (an older broker); {len(batch)} wait for it")
            continue
        if status == 400 and keyed == "lane":
            print(f"::warning::the account broker does not take the lead's decisions yet (an older broker); {len(batch)} wait for it")
            continue
        if status == 400 and keyed:
            print(f"::warning::the account broker does not take updates by creation key yet (an older broker); {len(batch)} wait for it")
            continue
        if status != 200:
            raise _refused(source, status, "the next tick sends the updates again")
        _keep_choice_results(results_path, data.get("results") or [])
        for result in data.get("results") or []:
            kind = result.get("result") if isinstance(result, dict) else None
            posted, present, failed = posted + (kind == "posted"), present + (kind == "present"), failed + (kind == "failed")
            if kind == "posted" and str(result.get("key") or "").startswith("done/"):
                # The lead's sweep closed an item that no event closed first
                # (the gate's note.py after a merge posts the same key):
                # named, so the event that missed it is fixed (docs/lead.md).
                print(f"Safety net: {name} item {prompts.one_line(str(result.get('item')), 40)} closed by "
                      f"{prompts.one_line(str(result.get('key'))[5:], 80)}, which no event had said")
            if kind == "failed":
                again = ("it is reported once and no longer sent; the status feed shows it" if result.get("why") == "no_item_for_key"
                         else "the next tick sends it again")
                print(f"::warning::{name} did not take an update for item {str(result.get('item'))[:36]} ({prompts.one_line(str(result.get('key')), 120)}): "
                      f"{prompts.one_line(str(result.get('why')), 80)}; {again}")
    mirrored = ""
    if cfg.hub is not None and cfg.hub.mirror_from == source.kind:
        # The tracker hub (docs/hub.md): the same outcomes, in the business's
        # internal workspace. Its own warning; after the tracker was told.
        try:
            mirrored = " " + mirror(broker, source, cfg.hub, updates, plan.get(f"{source.kind}_ghosts"))
        except NotDone as error:
            print(f"::warning::the internal workspace was not told this tick: {prompts.one_line(str(error), 400)}")
    return f"{name}: {posted} update(s) posted, {present} it had already, {failed} failed.{mirrored}"


# ----------------------------------------------------------------- mirror

MAX_MIRROR_ITEMS = 20
# What each outcome does to the internal item's state (Plane's groups).
# A merge is not the end (docs/plane.md, "Shipping"): merged and shipping are
# still started; live (it runs and its Done when holds) is completed.
MIRROR_STATES = {"picked": "group:started", "pr": "group:started", "needs": "group:started", "merged": "group:started", "shipping": "group:started",
                 "live": "group:completed", "closed": "group:cancelled"}


def mirror_items(updates: list, ghosts) -> list[dict]:
    """The tracker hub's mirror (docs/hub.md): for each update that says
    where a ghost's work stands (picked, a pull request, merged, closed,
    needs a person; never a refusal or a wait), one item for the broker's
    `/v1/hub/mirror`, with the ghost wearing that work when the Runs ledger
    names one."""
    ghosts = ghosts if isinstance(ghosts, dict) else {}
    out = []
    for update in updates:
        word = update["key"].split("/", 1)[0]
        if word not in MIRROR_STATES:
            continue
        ghost = ghosts.get(update["item"])
        out.append({"item": update["item"], "ghost": ghost if isinstance(ghost, str) and re.fullmatch(r"[a-z0-9][a-z0-9_]{0,39}", ghost) else None,
                    "key": update["key"], "text": update["text"], "links": update["links"], "state": MIRROR_STATES[word]})
    return out


def mirror(broker: str, source, hub, updates: list, ghosts) -> str:
    items = mirror_items(updates, ghosts)
    if not items:
        return "Nothing for the internal workspace."
    policy = {"body": hub.body, "titles": hub.titles, "trusted": list(hub.trusted_authors)}
    done = failed = 0
    reasons: dict = {}
    for start in range(0, len(items), MAX_MIRROR_ITEMS):
        body = json.dumps({"source": source.kind, "project": hub.project, "policy": policy, "items": items[start:start + MAX_MIRROR_ITEMS]},
                          separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, data = _call(broker, "/v1/hub/mirror", body, brokerclient.MAX_ANSWER_BYTES)
        if status != 200:
            raise _refused(source, status, "the next tick mirrors them again")
        for result in data.get("results") or []:
            ok = isinstance(result, dict) and result.get("result") == "mirrored"
            done, failed = done + ok, failed + (not ok)
            if not ok:
                why = result.get("why") if isinstance(result, dict) else None
                code = why if isinstance(why, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", why) else "other"
                reasons[code] = reasons.get(code, 0) + 1
    said = f"Internal workspace ({hub.workspace} {hub.project}): {done} mirrored, {failed} failed."
    # The broker's reason codes (`upsert_405`, ...), never a ticket: what to look at next.
    return said + (" Why: " + ", ".join(f"{code} x{n}" for code, n in sorted(reasons.items())) + "." if reasons else "")


# ----------------------------------------------------------------- create

MAX_CREATE_ITEMS = 10
MAX_CREATE_BYTES = 131072


def create(source, plan_path: str, directory: str) -> str:
    """The items for this tracker: Act's (this tick wrote their lines) and
    the plan's again (recent lines), each key once, Act's first. Their
    results are added to `tracker-results.json` in `directory`."""
    cfg = config.load()
    broker, name = _broker(cfg, source), source.name
    if not broker:
        return f"No {name} to create items in (tickets.{source.kind}, accounts.source or AGENT_BROKER_URL)."
    wanted, seen = [], set()
    for entry in (_read(os.path.join(directory, "tracker-create.json")).get("items") or []) + (_read(plan_path).get("tracker_resend") or []):
        made = entry.get("item") if isinstance(entry, dict) and entry.get("kind") == source.kind else None
        if isinstance(made, dict) and isinstance(made.get("key"), str) and made["key"] not in seen:
            seen.add(made["key"])
            wanted.append(made)
    if not wanted:
        return f"No item for {name} this tick."
    results = []
    # The parts of an item the lead split (`parts/...`, docs/lead.md) in
    # batches of their own, after the rest: a broker that refuses them
    # refuses no other item.
    plain = [made for made in wanted if not made["key"].startswith("parts/")]
    split = [made for made in wanted if made["key"].startswith("parts/")]
    batches = [plain[i:i + MAX_CREATE_ITEMS] for i in range(0, len(plain), MAX_CREATE_ITEMS)]
    batches += [split[i:i + MAX_CREATE_ITEMS] for i in range(0, len(split), MAX_CREATE_ITEMS)]
    for batch in batches:
        body = json.dumps({"items": batch}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(body) > MAX_CREATE_BYTES:
            raise NotDone("the items are larger than the broker takes; the next tick sends them again")
        status, data = _call(broker, f"/v1/{source.kind}/create", body, brokerclient.MAX_ANSWER_BYTES)
        if status != 200:
            _save(directory, source.kind, results)
            raise _refused(source, status, "the next tick sends the items again (each is made once, by its key)")
        results += [r for r in data.get("results") or [] if isinstance(r, dict)]
    _save(directory, source.kind, results)
    counts = {word: sum(1 for r in results if r.get("result") == word) for word in ("created", "present", "failed", "refused")}
    for result in results:
        if result.get("result") in ("failed", "refused"):
            print(f"::warning::{name} did not take item {prompts.one_line(str(result.get('key')), 120)}: {prompts.one_line(str(result.get('why')), 80)}; "
                  "the next tick sends it again")
    return f"{name}: {counts['created']} item(s) created, {counts['present']} made before, {counts['failed']} failed, {counts['refused']} refused."


def admin_propose(directory: str) -> str:
    """Act's proposals to the admin system (agentlib/adminrequests.py),
    entries of kind `admin` in `tracker-create.json`, to `POST
    /v1/admin/propose`, by this job's identity token. The broker checks every
    field against the tool's spec, keeps each key once and its own daily cap.
    A warning, never a failed tick: a proposal is a suggestion."""
    wanted = [e["item"] for e in (_read(os.path.join(directory, "tracker-create.json")).get("items") or [])
              if isinstance(e, dict) and e.get("kind") == "admin" and isinstance(e.get("item"), dict)][:3]
    if not wanted:
        return "No admin proposal this tick."
    cfg = config.load()
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/") if cfg.accounts_source == "broker" else ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        return "No broker to send the admin proposals to."
    body = json.dumps({"items": wanted}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    status, data = _call(broker, "/v1/admin/propose", body, brokerclient.MAX_ANSWER_BYTES)
    if status != 200:
        print(f"::warning::the broker answered {status} to the admin proposals; they were not sent")
        return "Admin proposals: not sent."
    results = [r for r in data.get("results") or [] if isinstance(r, dict)]
    for result in results:
        if result.get("result") in ("refused", "failed"):
            print(f"::warning::admin proposal {prompts.one_line(str(result.get('key')), 80)}: {result.get('result')} "
                  f"({prompts.one_line(str(result.get('why')), 120)})")
    counts = {word: sum(1 for r in results if r.get("result") == word) for word in ("proposed", "present", "refused", "failed")}
    return f"Admin proposals: {counts['proposed']} proposed, {counts['present']} sent before, {counts['refused']} refused, {counts['failed']} failed."


MAX_ACT_ITEMS = actrequests.MAX_PER_RUN    # the broker's acts.MAX_ITEMS


def admin_act(directory: str) -> str:
    """Act's acts for the business's own product (agentlib/actrequests.py),
    entries of kind `act` in `tracker-create.json`, to `POST /v1/admin/act`,
    a run's acts in one request (a later one may use what an earlier one
    made), by this job's identity token. The broker holds every field to the
    act's limits and every cost to the founders' budget, and keeps each key
    once. What became of each goes into `tracker-results.json` (kind `act`,
    with the digest's number) for the Status step, which says it on the
    digest. A warning, never a failed tick."""
    entries = [e for e in (_read(os.path.join(directory, "tracker-create.json")).get("items") or [])
               if isinstance(e, dict) and e.get("kind") == "act" and isinstance(e.get("item"), dict)][:actrequests.MAX_PER_TICK]
    if not entries:
        return "No act this tick."
    cfg = config.load()
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/") if cfg.accounts_source == "broker" else ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        return "No broker to send the acts to."
    runs: dict = {}
    for entry in entries:
        runs.setdefault(str(entry["item"].get("key", "")).rsplit("/", 1)[0], []).append(entry)
    shaped, made, refused = [], 0, 0
    for run, group in runs.items():
        items = [e["item"] for e in group][:MAX_ACT_ITEMS]
        body = json.dumps({"items": items}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, data = _call(broker, "/v1/admin/act", body, brokerclient.MAX_ANSWER_BYTES)
        if status != 200:
            print(f"::warning::the broker answered {status} to the acts of {prompts.one_line(run, 80)}; not sent (nothing was spent for them)")
            continue
        number = group[0].get("number") if isinstance(group[0].get("number"), int) else None
        for result in data.get("results") or []:
            if not isinstance(result, dict):
                continue
            made += result.get("result") in ("made", "present")
            refused += result.get("result") in ("refused", "failed", "unknown")
            if result.get("result") in ("refused", "failed", "unknown"):
                print(f"::warning::act {prompts.one_line(str(result.get('key')), 80)}: {result.get('result')} ({prompts.one_line(str(result.get('why')), 120)})")
            shaped.append({"kind": "act", "number": number, **{k: result.get(k) for k in ("key", "act", "result", "why", "made", "cost", "unit", "spent", "budget",
                                                                                         "left", "period", "estimate")}})
    if shaped:
        path = os.path.join(directory, "tracker-results.json")
        held = _read(path).get("results") or []
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"results": [r for r in held if isinstance(r, dict)] + shaped}, out, ensure_ascii=True)
    return f"Acts: {made} made (or made before), {refused} refused, failed or of unknown cost."


def _save(directory: str, kind: str, results: list[dict]) -> None:
    """`tracker-results.json`: {"results": [{kind, key, result, ref, url, ...}]},
    added to by each tracker's run of `create`."""
    path = os.path.join(directory, "tracker-results.json")
    held = _read(path).get("results") or []
    shaped = [{"kind": kind, **{k: r.get(k) for k in ("key", "result", "why", "ref", "url", "assignee") if isinstance(r.get(k), (str, type(None)))}}
              for r in results]
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"results": [r for r in held if isinstance(r, dict)] + shaped}, out, ensure_ascii=True)


# ------------------------------------------------------------------ notes

MAX_NOTES = 10
_NOTE_KEYS = {"run", "key", "anchor", "to", "text"}


def notes(plan_path: str) -> str:
    """Messages between ghosts (agentlib/ghostmessages.py), each into the
    receiver's session-store mailbox: the plan's `message_notes`, ten at a
    time, to `POST /v1/sessions/notes`. The store keeps each key once, so
    the plan sends a message again every tick for a while. Never a failed
    tick."""
    cfg = config.load()
    if cfg.accounts_source != "broker":
        return "No broker: no message between ghosts is sent."
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker or not brokerclient.BROKER_URL_RE.fullmatch(broker):
        return "No broker address: no message between ghosts is sent."
    wanted = [n for n in _read(plan_path).get("message_notes") or [] if isinstance(n, dict) and set(n) == _NOTE_KEYS]
    if not wanted:
        return "No message between ghosts this tick."
    counts = {"sent": 0, "present": 0, "failed": 0}
    for start in range(0, len(wanted), MAX_NOTES):
        body = json.dumps({"notes": wanted[start:start + MAX_NOTES]}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, data = _call(broker, "/v1/sessions/notes", body, brokerclient.MAX_ANSWER_BYTES)
        if status in OLDER_BROKER:
            raise NotDone(f"the account broker has no route for messages between ghosts (it answered {status}); they are sent again by a later tick")
        if status != 200:
            raise NotDone(f"the account broker answered {status} to the messages between ghosts; the next tick sends them again")
        for result in data.get("results") or []:
            kind = result.get("result") if isinstance(result, dict) else None
            if kind in counts:
                counts[kind] += 1
    return f"Messages between ghosts: {counts['sent']} sent, {counts['present']} the store had already, {counts['failed']} failed."


class _Notes:
    """The notes step, in the shape `_one` reports by."""
    name = "Messages"


class _Choices:
    """The choices step, in the shape `_one` reports by."""
    name = "Choices"


def _choice_broker() -> str:
    cfg = config.load()
    if cfg.accounts_source != "broker":
        return ""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    return broker if broker and brokerclient.BROKER_URL_RE.fullmatch(broker) else ""


def fetch_choices(directory: str) -> str:
    """The choices people made on cards that are still to carry out
    (docs/sessions.md, "Choices"), from the session store through the
    broker (`POST /v1/sessions/choices`), into `choices.json` for the plan.
    Never a failed tick: a broker without the route is one line."""
    broker = _choice_broker()
    if not broker:
        return "No broker: no choice on a card is read."
    status, data = _call(broker, "/v1/sessions/choices", b'{"after":0}', brokerclient.MAX_ANSWER_BYTES)
    if status in OLDER_BROKER:
        return f"The account broker has no route for choices yet (it answered {status})."
    if status != 200 or not isinstance(data.get("choices"), list):
        raise NotDone(f"the account broker answered {status} to the choices on cards; they are read again next tick")
    handle = os.open(os.path.join(directory, "choices.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"choices": data["choices"]}, out, ensure_ascii=True, separators=(",", ":"))
    return f"{len(data['choices'])} choice(s) on cards to carry out; the plan decides each."


class _Questions:
    """The parked questions' step, in the shape `_one` reports by."""
    name = "Parked questions"


def fetch_questions(directory: str) -> str:
    """The questions this business's ghosts' runs asked that were settled in
    the last parking.DAYS days (docs/how-it-works.md, "A parked run"), from
    the session store through the broker (`POST /v1/sessions/questions`),
    into `questions.json` for the plan: states only, never a word of a
    question or an answer. Never a failed tick: a broker without the route
    is one line, and a parked run then simply stays parked."""
    broker = _choice_broker()
    if not broker:
        return "No broker: no parked question is read."
    status, data = _call(broker, "/v1/sessions/questions", json.dumps({"days": parking.DAYS}).encode("ascii"), brokerclient.MAX_ANSWER_BYTES)
    if status in OLDER_BROKER:
        return f"The account broker has no route for parked questions yet (it answered {status})."
    if status != 200 or not isinstance(data.get("questions"), list):
        raise NotDone(f"the account broker answered {status} to the parked questions; they are read again next tick")
    handle = os.open(os.path.join(directory, "questions.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"questions": data["questions"][:parking.MAX_QUESTIONS]}, out, ensure_ascii=True, separators=(",", ":"))
    return f"{len(data['questions'])} settled question(s) of the ghosts' runs; the plan matches them to its parked runs."


class _Events:
    """The events step, in the shape `_one` reports by."""
    name = "Schedule events"


EVENTS_FILE = "events.json"


def fetch_events(directory: str) -> str:
    """What the planner needs to see the events its jobs start on and GitHub
    cannot tell it (docs/schedules.md, "Starting on an event"), into
    `events.json`: the tracker index of the Plane projects a job's `on.tracker`
    names (`POST /v1/plane/index`, metadata only), and for each job with
    `on.admin` the fingerprint of its one named read (`POST
    /v1/admin/fingerprint`, a hash, never the numbers), asked with the job's
    own audience. Nothing when no job starts on these. Never a failed tick."""
    from agentlib import schedules as schedules_mod

    try:
        jobs = [s for s in schedules_mod.load_all(os.path.join(config.repo_root(), "schedules")) if getattr(s, "on", None)]
    except (OSError, schedules_mod.ScheduleError) as error:
        return f"The schedules do not load ({prompts.one_line(str(error), 120)}): no events read."
    projects = sorted({s.on["tracker"]["project"] for s in jobs if "tracker" in s.on})
    reads = [s for s in jobs if "admin" in s.on]
    if not projects and not reads:
        return "No job starts on a tracker item or an admin read."
    broker = _choice_broker()
    if not broker:
        return "No broker: no tracker item or admin read is checked for events."
    out, said = {"schema": 1, "tracker": None, "fingerprints": {}}, []
    if projects:
        status, data = _call(broker, "/v1/plane/index", json.dumps({"projects": projects[:10]}).encode("ascii"), MAX_ITEMS_BYTES)
        if status == 200 and isinstance(data.get("projects"), list):
            out["tracker"] = {"projects": data["projects"]}
            said.append(f"the tracker index of {len(projects)} project(s)")
        else:
            said.append(f"no tracker index (the broker answered {status})")
    for job in reads:
        body = {"schema": 1, "queries": [job.on["admin"]["read"]], "audience": getattr(job, "audience", "members")}
        status, data = _call(broker, "/v1/admin/fingerprint", json.dumps(body).encode("ascii"), brokerclient.MAX_ANSWER_BYTES)
        results = data.get("results") if status == 200 and isinstance(data.get("results"), dict) else {}
        found = (results.get(job.on["admin"]["read"]) or {}).get("fingerprint")
        out["fingerprints"][job.id] = {job.on["admin"]["read"]: found} if isinstance(found, str) else {}
    if reads:
        said.append(f"{sum(1 for v in out['fingerprints'].values() if v)} of {len(reads)} admin read(s) fingerprinted")
    handle = os.open(os.path.join(directory, EVENTS_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as file:
        json.dump(out, file, ensure_ascii=True, separators=(",", ":"))
    return "Events: " + "; ".join(said) + "."


CHOICE_TRACKER_FILE = "choice-tracker-results.json"
NOT_TAKEN = ("Refused: the tracker did not take the change (in Plane only a project admin can decide a proposal waiting in its intake, "
             "and the system's account is not one).")


def _keep_choice_results(results_path: str, results: list) -> None:
    """The tracker's answers to the updates that carry a person's choice
    (key `choice/<id>`), beside the results, for `report_choices`."""
    mine = [r for r in results if isinstance(r, dict) and str(r.get("key") or "").startswith("choice/")]
    if not mine or not results_path:
        return
    path = os.path.join(os.path.dirname(results_path), CHOICE_TRACKER_FILE)
    held = _read(path).get("results") or []
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump({"results": [r for r in held if isinstance(r, dict)] + mine}, out, ensure_ascii=True)


def tracker_outcome(outcome: dict, answers: dict) -> dict | None:
    """A choice the tracker decides (accept, decline): its outcome only from
    the tracker's answer, read back there. Taken: the line Act planned. Not
    taken, or not answered as expected: refused, with why. No answer yet:
    None (said on a later tick)."""
    answer = answers.get(f"choice/{outcome['choice_id']}")
    if answer is None:
        return None
    if answer.get("result") in ("posted", "present") and answer.get("intake", "ordinary") in ("ok", "ordinary") \
            and answer.get("state", "ok") in ("ok", "none"):
        return {"choice_id": outcome["choice_id"], "state": "done", "line": outcome["line"]}
    if answer.get("intake") == "not_taken":
        return {"choice_id": outcome["choice_id"], "state": "refused", "line": NOT_TAKEN}
    why = prompts.one_line(str(answer.get("why") or answer.get("intake") or answer.get("state") or "no answer"), 60)
    return {"choice_id": outcome["choice_id"], "state": "refused", "line": f"Refused: the tracker did not take the change ({why})."}


def report_choices(plan_path: str, directory: str) -> str:
    """What came of each choice (the plan's refusals, Act's outcomes, and
    for an accept or a decline the tracker's own answer), to the session
    store through the broker, once each; the card shows the line."""
    broker = _choice_broker()
    answers = {r.get("key"): r for r in _read(os.path.join(directory, CHOICE_TRACKER_FILE)).get("results") or [] if isinstance(r, dict)}
    wanted = []
    for o in (_read(plan_path).get("choice_outcomes") or []) + (_read(os.path.join(directory, "choice-results.json")).get("outcomes") or []):
        # `url`: the pull request a change to a scheduled job was made in.
        if not isinstance(o, dict) or set(o) - {"url"} != {"choice_id", "state", "line"}:
            continue
        if o["state"] == "tracker":
            o = tracker_outcome(o, answers)
            if o is None:
                continue
        wanted.append(o)
    if not broker or not wanted:
        return "No outcome of a choice to tell."
    told = 0
    for outcome in wanted[:50]:
        body = json.dumps(outcome, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, _data = _call(broker, "/v1/sessions/choices/outcome", body, brokerclient.MAX_ANSWER_BYTES)
        if status == 400 and outcome.get("url"):
            # A broker from before the address: the outcome without it, so the card is not left waiting.
            body = json.dumps({k: v for k, v in outcome.items() if k != "url"}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
            status, _data = _call(broker, "/v1/sessions/choices/outcome", body, brokerclient.MAX_ANSWER_BYTES)
        told += status == 200
    return f"Choices: {told} of {len(wanted)} outcome(s) told to the session store."


def _one(source, step, *arguments) -> None:
    """One source's step, which never fails the tick: whatever goes wrong
    is one warning."""
    try:
        print(step(source, *arguments))
    except BaseException as error:  # noqa: BLE001  (nothing here may fail the tick, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        print(f"::warning::{source.name}: {prompts.one_line(words, 500)}")


def main(argv=None) -> int:
    """`fetch DIR` and `report PLAN DIR` (tick.yml) do every source, each
    with its own file in DIR (`plane.json`, `plane-results.json`, ...);
    `fetch KIND FILE` and `report KIND PLAN RESULTS` do one."""
    arguments = sys.argv[1:] if argv is None else list(argv)
    source = trackers.by_kind(arguments[1]) if len(arguments) > 1 else None
    if arguments[:1] == ["fetch"] and source and len(arguments) == 3:
        _one(source, fetch, arguments[2])
    elif arguments[:1] == ["report"] and source and len(arguments) == 4:
        _one(source, report, arguments[2], arguments[3])
    elif arguments[:1] == ["fetch"] and len(arguments) == 2 and not source:
        for each in trackers.SOURCES:
            _one(each, fetch, os.path.join(arguments[1], f"{each.kind}.json"))
        _one(_Choices, lambda _source, directory: fetch_choices(directory), arguments[1])
        _one(_Questions, lambda _source, directory: fetch_questions(directory), arguments[1])
        _one(_Events, lambda _source, directory: fetch_events(directory), arguments[1])
    elif arguments[:1] == ["report"] and len(arguments) == 3 and not source:
        for each in trackers.SOURCES:
            _one(each, report, arguments[1], os.path.join(arguments[2], f"{each.kind}-results.json"))
        _one(_Notes, lambda _source, plan: notes(plan), arguments[1])
        _one(_Choices, lambda _source, plan, directory: report_choices(plan, directory), arguments[1], arguments[2])
    elif arguments[:1] == ["create"] and len(arguments) == 3 and not source:
        try:
            os.remove(os.path.join(arguments[2], "tracker-results.json"))
        except OSError:
            pass
        for each in trackers.SOURCES:
            _one(each, create, arguments[1], arguments[2])
        try:
            print(admin_propose(arguments[2]))
        except NotDone as error:
            print(f"::warning::the admin proposals were not sent: {error}")
        try:
            print(admin_act(arguments[2]))
        except Exception as error:  # noqa: BLE001  (never a failed tick)
            print(f"::warning::the acts were not sent: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")
    else:
        kinds = "|".join(each.kind for each in trackers.SOURCES)
        print(f"usage: tickets_tick.py fetch DIR | report PLAN DIR | create PLAN DIR | fetch {kinds} FILE | report {kinds} PLAN RESULTS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
