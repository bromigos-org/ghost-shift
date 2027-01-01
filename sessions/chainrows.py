"""A ghost's run on the lab forge as a chain of runs (docs/sessions.md, "The
run chain"; migration 115).

One start line, one chain; one row per step of it, moving forward only. The
account broker is the only caller: it starts the runs, proves who they are
and carries their files (broker/runchain.py has the rules of who may ask for
what). This side keeps the rows and says, for each ask, what became true.
Every ask is safe to send twice.

One route, `POST /v1/chain`, `{"schema": 1, "do": <a name in ASKS>, ...}`,
each checked here against its own form and answered inside the caller's
transaction as the one company it is for. A refusal is an answer too
(`{"refused": <why>}`), never an error: the broker logs it and says it on.

Part of the session store's image. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

__all__ = ["ASKS", "TRIES", "check", "answer"]

SCHEMA = 1
TRIES = 3
# How soon the broker looks at the forge again for a run it knows of.
LOOK = timedelta(minutes=2)
# The first look at a start whose answer was lost: by then the forge shows the run, or never made one.
LOST = timedelta(minutes=1)
# A step the forge would not take (its room closed, the forge away): no try is spent, but not for ever.
HELD_MOST = timedelta(hours=6)
# How long a home step may wait for something outside, all its waits together.
WAIT_MOST = timedelta(hours=3)
GIVEN_UP = "given up by the run that asked for it"
UNBEGUN_WAIT, MOST_UNBEGUN_WAIT = timedelta(minutes=1), 10      # after a run whose job never began: 1, 2, ... 10 minutes, until HELD_MOST
# How long the files stay. What goes in is large and of no use once the chain is over; what comes out is small, and the
# next round of the same work reads it. Nothing stays longer than KEEP_MOST after it came.
KEEP_IN, KEEP_OUT, KEEP_MOST = timedelta(hours=1), timedelta(hours=24), timedelta(hours=30)
# Work that waits for its ticket's next round (`end` with `keep`): a copy of the result, and of nothing else. One a ticket,
# none larger than KEEP_ONE, all of a company's together no more than KEEP_ALL; what does not fit is not kept, and that is said.
KEEP_WORK, KEEP_ONE, KEEP_ALL = timedelta(days=14), 64 * 1024 ** 2, 10 * 1024 ** 3
# Longer than the broker lets one file take (runfiles.py): what was let in this lately may still be coming.
ON_ITS_WAY = timedelta(minutes=10)
# Whole chains, their run numbers' rows aside, are forgotten this long after they ended.
FORGET = timedelta(days=30)
MOST_RUNS, MOST_DUE, MOST_SHOWN, MOST_SWEPT = 500, 20, 500, 200
MOST_FILES = 6
MOST_PUTS = 12             # tries to send a file, one grant: a hostile job can't fill the storage
MAX_WORDS = 12 * 1024

START_RE = re.compile(r"st-[0-9a-f]{32}")
STEP_RE = re.compile(r"[a-z][a-z-]{0,30}")
NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
RUN_RE = re.compile(r"[1-9][0-9]{0,17}")
HASH_RE = re.compile(r"[0-9a-f]{64}")
SHARED_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}")
FOR_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}")
KEY_RE = re.compile(r"[a-z0-9][A-Za-z0-9@._/-]{1,399}")
REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
WORKFLOW_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,60}\.yml")
WHY_RE = re.compile(r"[a-z0-9][a-z0-9_ .:-]{0,199}")


def _said(pattern):
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _whole(low: int, high: int):
    return lambda value: type(value) is int and low <= value <= high


def _one(*words):
    return lambda value: isinstance(value, str) and value in words


def _or_null(form):
    return lambda value: value is None or form(value)


def _words(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) for k in value) and len(json.dumps(value, separators=(",", ":"))) <= MAX_WORDS


def _name(value) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 200 and value.isprintable()


def _pod(value) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 260 and value.isprintable()


def _files(value) -> bool:
    """{name: {"sha256", "bytes", "shared"?} | {"from": "<step>/<in|out>/<name>"}}"""
    if not isinstance(value, dict) or len(value) > MOST_FILES:
        return False
    for name, entry in value.items():
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or not isinstance(entry, dict):
            return False
        if set(entry) == {"from"}:
            step, _, rest = entry["from"].partition("/") if isinstance(entry["from"], str) else ("", "", "")
            way, _, named = rest.partition("/")
            if not STEP_RE.fullmatch(step) or way not in ("in", "out") or not NAME_RE.fullmatch(named):
                return False
        elif set(entry) - {"shared"} != {"sha256", "bytes"} or not _said(HASH_RE)(entry["sha256"]) or not _whole(1, 2 ** 40)(entry["bytes"]) \
                or not _said(SHARED_RE)(entry.get("shared", "a@" + "0" * 40)):
            return False
    return True


def _runs(value) -> bool:
    return isinstance(value, list) and 1 <= len(value) <= MOST_RUNS and all(isinstance(r, str) and RUN_RE.fullmatch(r) for r in value)


def _keys(value) -> bool:
    return isinstance(value, list) and 1 <= len(value) <= MOST_SWEPT and all(isinstance(k, str) and KEY_RE.fullmatch(k) for k in value)


_START, _STEP, _TRY, _RUN = _said(START_RE), _said(STEP_RE), _whole(1, TRIES), _said(RUN_RE)
_ELSE = lambda value: value == "" or _STEP(value)                    # noqa: E731
_AT = {"start": _START, "step": _STEP, "try": _TRY}
_GRANT = {"grant": _said(HASH_RE), "seconds": _whole(60, 86400)}
_NEXT = {"step": _STEP, "place": _one("home", "room"), "then": _or_null(_STEP), "else": _ELSE, "words": _words}

_ROUND = {"start": _START, "name": _name, "words": _words, "step": _STEP, "else": _ELSE}


def _round(value) -> bool:
    return isinstance(value, dict) and set(value) == set(_ROUND) and all(check(value[name]) for name, check in _ROUND.items()) and value["step"] != value["else"]


# What may be asked, and each one's exact form.
ASKS = {
    # A chain begins: its first run (`step`, a home step) is ready to be started.
    "begin": {"start": _START, "home": _said(REPOSITORY_RE), "kind": _STEP, "name": _name, "words": _words, "step": _STEP, "else": _ELSE},
    # A home run asks for the next step, with its files. `run` is the asking run's, proved by the broker.
    "ask": {**_NEXT, "start": _START, "by": _STEP, "by_try": _TRY, "run": _RUN, "files": _files, **_GRANT},
    # The rows to start now, each taken (`started`) before the forge is asked.
    "take": {"most": _whole(1, MOST_DUE)},
    # What the forge answered: the run, and how the broker knows it is this row's.
    "sent": {**_AT, "turn": _whole(1, 10 ** 6), "run": _RUN, "repository": _said(REPOSITORY_RE), "workflow": _said(WORKFLOW_RE), "proved": _one("answer", "inputs")},
    # The forge started nothing: the same try again, `seconds` from now.
    "unsent": {**_AT, "turn": _whole(1, 10 ** 6), "why": _said(WHY_RE), "seconds": _whole(5, 3600)},
    # The rows whose run nobody has heard of for a while.
    "watch": {"most": _whole(1, MOST_DUE)},
    "look": {**_AT, "turn": _whole(1, 10 ** 6), "seconds": _whole(5, 3600)},
    # That run ended, and left no result.
    "ended": {**_AT, "run": _RUN, "why": _said(WHY_RE)},
    # A run says it is there: a room's gate (`room`), or a home run's job, which gets a grant to read.
    "register": {**_AT, "place": _one("room"), "run": _RUN},
    "open": {**_AT, "run": _RUN, **_GRANT},
    # The model's job of a registered run, once.
    "claim": {**_AT, "run": _RUN, "pod": _pod, **_GRANT},
    # A home run is done: with the chain (`over`), or it goes to its `else` step at once (`stop`). `next`: the same ticket's
    # next round begins as this chain ends, both or neither. `words` (may be left out): what a `stop` tells its `else` step.
    # `keep` (may be left out; with `over` alone): the steps whose results wait for the ticket's next round.
    "end": {**_AT, "run": _RUN, "keep": lambda value: value is None or (isinstance(value, list) and 1 <= len(value) <= 4 and all(map(_STEP, value))), "to": _one("over", "stop"), "why": _or_null(_said(WHY_RE)), "next": _or_null(_round), "words": _or_null(_words)},
    # A home run ends to wait for something outside, without a runner: the same step and try again in `seconds`, or as
    # soon as `woke` says that commit's checks are done.
    "wait": {**_AT, "run": _RUN, "for": _or_null(_said(FOR_RE)), "seconds": _whole(30, 1800)},
    "woke": {"for": _said(FOR_RE)},
    # Which home run's try a grant of `open` is, for the broker's other routes, which take it for who asks. `on`: that try goes on.
    # Without it the grant is good for one thing: to ask again what was answered already (`ask`, `end`).
    "holder": {"grant": _said(HASH_RE)},
    # Files, by grant. `file`: where one to read is. `put`: may this be sent, and where to. `kept`: it is there.
    "file": {"grant": _said(HASH_RE), "step": _STEP, "way": _one("in", "out"), "name": _said(NAME_RE)},
    "put": {"grant": _said(HASH_RE), "step": _STEP, "name": _said(NAME_RE), "sha256": _said(HASH_RE), "bytes": _whole(1, 2 ** 40)},
    "kept": {"grant": _said(HASH_RE), "step": _STEP, "name": _said(NAME_RE), "key": _said(KEY_RE), "sha256": _said(HASH_RE)},
    # An earlier chain's results, for a home run that goes on from them. `earlier`: its start, or the number of one of its home runs.
    "earlier": {**_AT, "run": _RUN, "earlier": lambda value: _START(value) or _RUN(value), **_GRANT},
    "sweep": {"most": _whole(1, MOST_SWEPT)},
    "swept": {"keys": _keys},
    # The copies of kept results the broker has yet to make in the storage, and one that is made.
    "copies": {"most": _whole(1, MOST_SWEPT)},
    "copied": {"key": _said(KEY_RE)},
    # Whose work is kept, of one control repository; and what need not be any more: chains of it by their starts, or a ticket's
    # (`ticket`: its work landed, or it closed).
    "keeps": {"home": _said(REPOSITORY_RE)},
    "letgo": {"home": _or_null(_said(REPOSITORY_RE)), "starts": _or_null(lambda value: isinstance(value, list) and 1 <= len(value) <= MOST_SHOWN and all(map(_START, value))),
              "ticket": _or_null(lambda value: isinstance(value, dict) and set(value) == {"repo", "issue"} and all(isinstance(v, str) and 1 <= len(v) <= 100 for v in value.values()))},
    # What runs were started for. A run with no row is null: nobody knows.
    "runs": {"runs": _runs},
    # The chains that are open, of all control repositories or one, and those that ended in the last `hours`: for the
    # planner (what runs now), `flow` and the shift doctor.
    "show": {"home": _or_null(_said(REPOSITORY_RE)), "kind": _or_null(_STEP), "hours": _whole(0, 360), "before": _or_null(_START), "most": _whole(1, MOST_SHOWN)},
}


def check(data) -> dict | None:
    """The ask, or None when it is not one."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("do"), str) or data["do"] not in ASKS:
        return None
    form = ASKS[data["do"]]
    if data["do"] == "end":
        data = {"words": None, "keep": None, **data}
    if set(data) != {"schema", "do", *form} or not all(good(data[name]) for name, good in form.items()):
        return None
    # What comes back from the room is always looked at by a home step; a home step itself says what comes next.
    if data["do"] == "ask" and (data["place"] == "room") != (data["then"] is not None):
        return None
    # Page by page only with what ended lately: a round that began as its last one ended may come too late for the page it belongs
    # on, and with the ended one there its ticket is never missing. Who starts work from this reads it whole.
    if data["do"] == "show" and data["before"] is not None and data["hours"] == 0:
        return None
    # And no step comes after itself. (`then` may be `else`: the last step takes the result, or the reason there is none.)
    if data["do"] in ("begin", "ask") and data["step"] in (data["else"], data.get("then")):
        return None
    return dict(data)


def answer(conn, tenant_id: str, ask: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    return {"schema": SCHEMA, **_DOES[ask["do"]](conn, tenant_id, ask, now)}


# ------------------------------------------------------------------ the rows

_COLUMNS = ("start_key", "step", "place", "then_step", "else_step", "words", "asked_by", "asked_try", "state", "try", "unbegun", "turn", "run_id", "pod", "why", "look_at", "held_since", "waits_for", "waiting_since", "end_said",
            "created_at", "started_at", "registered_at", "claimed_at", "settled_at")
_PICK = "SELECT " + ", ".join(_COLUMNS) + " FROM run_chain_step WHERE tenant_id = %s AND "


def _json(value) -> str:
    return json.dumps(_plain(value), separators=(",", ":"), sort_keys=True)


def _plain(value):
    """A whole number as one, as Postgres gives it back: what was kept and what is said again read the same."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _about(words: dict) -> dict:
    """The ticket a start's words name, and whether its runs may read the lab (`lab`): what no later round can change."""
    return {k: words[k] for k in ("repo", "issue", "subject", "lab") if k in words}


def _machine(words: dict) -> dict:
    """The kind of machine this chain's room steps ask for, when the start named one: the broker's to read (runchain.py `Step.on`)."""
    return {"machine": words["machine"]} if isinstance(words.get("machine"), str) else {}


def _names_ticket(about: dict) -> bool:
    text = lambda name: isinstance(about.get(name), str) and about[name].strip() != ""  # noqa: E731
    return text("repo") and (text("issue") or text("subject") or (type(about.get("issue")) is int and about["issue"] > 0))


def _iso(at) -> str | None:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if at is not None else None


def _refused(why: str, **more) -> dict:
    return {"refused": why, **more}


def _chain(conn, tenant: str, start: str) -> dict | None:
    """The chain, held until this transaction ends: of two asks about one chain at once, one waits."""
    row = conn.execute("SELECT home, kind, name, words, state, why FROM run_chain WHERE tenant_id = %s AND start_key = %s FOR UPDATE", (tenant, start)).fetchone()
    return dict(zip(("home", "kind", "name", "words", "state", "why"), row)) if row else None


def _step(conn, tenant: str, start: str, step: str) -> dict | None:
    row = conn.execute(_PICK + "start_key = %s AND step = %s", (tenant, start, step)).fetchone()
    return dict(zip(_COLUMNS, row)) if row else None


def _set(conn, tenant: str, row: dict, **to) -> None:
    conn.execute(f"UPDATE run_chain_step SET {', '.join(f'{name} = %s' for name in to)} WHERE tenant_id = %s AND start_key = %s AND step = %s",
                 (*to.values(), tenant, row["start_key"], row["step"]))
    row.update(to)


def _add(conn, tenant: str, start: str, step: str, place: str, then, other: str, words: dict, by: str, state: str, now) -> None:
    conn.execute("INSERT INTO run_chain_step (tenant_id, start_key, step, place, then_step, else_step, words, asked_by, state, look_at, created_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", (tenant, start, step, place, then, other, _json(words), by, state, now, now))


def _mine(conn, tenant: str, ask: dict, step: str = "step", number: str = "try") -> tuple:
    """(the chain, the row, None) when the ask names the row's own try and run, still going; else (.., .., why)."""
    chain = _chain(conn, tenant, ask["start"])
    row = _step(conn, tenant, ask["start"], ask[step]) if chain else None
    if row is None:
        return chain, None, "unknown"
    if row["try"] != ask[number] or row["state"] in ("asked", "ready"):
        return chain, row, "old_try"
    if row["run_id"] is None:
        return chain, row, "unknown_run"
    if row["run_id"] != ask["run"]:
        return chain, row, "another_run"
    if row["state"] in ("result", "failed") or chain["state"] != "open":
        return chain, row, "over"
    return chain, row, None


def _files_of(conn, tenant: str, start: str, step: str | None = None) -> dict:
    """{step: {"in" | "out": {name: {"sha256", "bytes", "kept"}}}}"""
    out: dict = {}
    for name, way, by, sha, size, kept, gone, run in conn.execute(
            "SELECT f.name, f.way, f.step, o.sha256, o.bytes, f.kept_at, o.deleted_at, f.run_id FROM run_chain_file f JOIN run_chain_object o "
            "USING (tenant_id, object_key) WHERE f.tenant_id = %s AND f.start_key = %s AND (%s::text IS NULL OR f.step = %s) ORDER BY f.step, f.way, f.name",
            (tenant, start, step, step)):
        out.setdefault(by, {"in": {}, "out": {}})[way][name] = {"sha256": sha, "bytes": size, "kept": kept is not None and gone is None,
                                                              **({"run": run} if run else {})}
    return out


def _grant(conn, tenant: str, row: dict, kind: str, ask: dict, now, reads: str = "") -> None:
    what = (row["start_key"], row["step"], row["try"], kind, reads or row["start_key"])
    if conn.execute("INSERT INTO run_chain_grant (tenant_id, grant_hash, start_key, step, try, kind, reads, until) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, grant_hash) DO NOTHING RETURNING 1", (tenant, ask["grant"], *what, now + timedelta(seconds=ask["seconds"]))).fetchone():
        return
    if conn.execute("SELECT start_key, step, try, kind, reads FROM run_chain_grant WHERE tenant_id = %s AND grant_hash = %s",
                    (tenant, ask["grant"])).fetchone() != what:             # the same ask again finds its own
        raise ValueError("a grant for two things")


def _give_up(conn, tenant: str, row: dict, now) -> None:
    """A step `row` asked for whose files never all came: it will never start."""
    conn.execute("UPDATE run_chain_step SET state = 'failed', why = %s, settled_at = %s "
                 "WHERE tenant_id = %s AND start_key = %s AND asked_by = %s AND state = 'asked'", (GIVEN_UP, now, tenant, row["start_key"], row["step"]))


def _end_grants(conn, tenant: str, row: dict, left: str = "") -> None:
    """This try is done: its own grants (but for the kind `left`), and that of a step it asked for whose files never all came."""
    conn.execute("DELETE FROM run_chain_grant WHERE tenant_id = %s AND start_key = %s AND ((step = %s AND kind <> %s) OR step IN (SELECT step FROM run_chain_step "
                 "WHERE tenant_id = %s AND start_key = %s AND asked_by = %s AND state = 'asked'))",
                 (tenant, row["start_key"], row["step"], left, tenant, row["start_key"], row["step"]))


def _over(conn, tenant: str, start: str, state: str, why, now) -> None:
    conn.execute("UPDATE run_chain SET state = %s, why = %s, over_at = %s WHERE tenant_id = %s AND start_key = %s AND state = 'open'",
                 (state, why, now, tenant, start))


def _next(conn, tenant: str, chain: dict, row: dict, step: str, now, words: dict | None = None) -> None:
    """The home step after `row`, ready to be started. Made in the transaction that settles `row`: there is never a
    result without its next step."""
    if _step(conn, tenant, row["start_key"], step) is None:
        # A home step's own failure goes to the same place as the step's before it; the last one's fails the chain.
        _add(conn, tenant, row["start_key"], step, "home", None, row["else_step"] if step != row["else_step"] else "", words or {}, row["step"], "ready", now)
    else:           # refused where it is asked for (`_ask`); were it ever so, the chain says it and doesn't wait
        _over(conn, tenant, row["start_key"], "failed", f"{row['step']}: its next step {step} was there before"[:200], now)


def _fail(conn, tenant: str, chain: dict, row: dict, why: str, now) -> None:
    _set(conn, tenant, row, state="failed", why=why[:200], settled_at=now)
    _end_grants(conn, tenant, row)
    _give_up(conn, tenant, row, now)
    if row["else_step"]:
        _next(conn, tenant, chain, row, row["else_step"], now)
    else:
        _over(conn, tenant, row["start_key"], "failed", f"{row['step']}: {why}"[:200], now)


# ------------------------------------------------------------------- starting

def _begin(conn, tenant, ask, now) -> dict:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"run_chain:{tenant}:{ask['start']}",))
    chain = _chain(conn, tenant, ask["start"])
    if chain is None:
        conn.execute("INSERT INTO run_chain (tenant_id, start_key, home, kind, name, words, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (tenant, ask["start"], ask["home"], ask["kind"], ask["name"], _json(ask["words"]), now))
        _add(conn, tenant, ask["start"], ask["step"], "home", None, ask["else"], {}, "", "ready", now)
        return {"result": "begun"}
    first = _step(conn, tenant, ask["start"], ask["step"])
    if ((chain["home"], chain["kind"], chain["name"], _json(chain["words"])) != (ask["home"], ask["kind"], ask["name"], _json(ask["words"]))
            or first is None or (first["asked_by"], first["else_step"]) != ("", ask["else"])):
        return _refused("asked_differently")
    return {"result": "same"}


def _ask(conn, tenant, ask, now) -> dict:
    chain, by, why = _mine(conn, tenant, ask, "by", "by_try")
    if by is not None and by["place"] != "home":
        return _refused("another_step")
    held = _step(conn, tenant, ask["start"], ask["step"]) if chain else None
    # The asker is done once its step is ready, so its answer may have been lost: the same ask gets the row again.
    again = why == "over" and by["state"] == "result" and held is not None and held["asked_by"] == by["step"] and (chain["state"] == "open" or held["state"] != "asked")
    if why and not again:
        return _refused(why)
    if held is not None and held["asked_by"] != by["step"]:
        return _refused("asked_differently")
    if ask["step"] == by["else_step"]:
        return _refused("asked_differently")        # where its own failure goes: asked for, it would be there already, and nothing would take that
    # What comes after it isn't there yet: a chain goes on, never back.
    if (held is None or held["state"] == "asked") and any(step and _step(conn, tenant, ask["start"], step) for step in (ask["then"], ask["else"])):
        return _refused("asked_differently")
    # Held against the sweep: what is found here stays until this is written.
    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 0))", (f"run_chain:{tenant}:sweep",))
    there = {}
    if held is None or held["state"] == "asked":
        for name, entry in ask["files"].items():
            if "from" in entry:
                there[name] = _here(conn, tenant, ask["start"], *entry["from"].split("/"))
                if there[name] is None:
                    return _refused("no_such_file", file=name)
    if held is None:
        # One next step, or none: a run that asked for one can't ask for another beside it.
        if conn.execute("SELECT 1 FROM run_chain_step WHERE tenant_id = %s AND start_key = %s AND asked_by = %s", (tenant, ask["start"], by["step"])).fetchone():
            return _refused("asked_differently")
        _add(conn, tenant, ask["start"], ask["step"], ask["place"], ask["then"], ask["else"], ask["words"], by["step"], "asked", now)
        conn.execute("UPDATE run_chain_step SET asked_try = %s WHERE tenant_id = %s AND start_key = %s AND step = %s", (by["try"], tenant, ask["start"], ask["step"]))
        held = _step(conn, tenant, ask["start"], ask["step"])
    elif held["state"] == "asked" and _asked_same(conn, tenant, ask, held):
        # The same words again: what came of its files stays, and only the rest is to be sent.
        send = [name for (name,) in conn.execute("SELECT name FROM run_chain_file WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = 'in' "
                                                 "AND kept_at IS NULL ORDER BY name", (tenant, ask["start"], ask["step"])).fetchall()]
        _set(conn, tenant, held, asked_try=by["try"])
        _grant(conn, tenant, held, "ask", ask, now)
        return {"step": held["step"], "try": held["try"], "state": held["state"], "send": send}
    elif held["state"] == "asked" and held["asked_try"] >= by["try"]:
        return _refused("asked_differently")        # which of the two came first, nobody can say
    elif held["state"] == "asked":
        # Nothing was started from it: a new try of the asker says it anew, and what it says counts.
        _set(conn, tenant, held, asked_try=by["try"], place=ask["place"], words=_json(ask["words"]), then_step=ask["then"], else_step=ask["else"])
        conn.execute("DELETE FROM run_chain_grant WHERE tenant_id = %s AND start_key = %s AND step = %s", (tenant, ask["start"], ask["step"]))
        conn.execute("DELETE FROM run_chain_file WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = 'in'", (tenant, ask["start"], ask["step"]))
    elif not _asked_same(conn, tenant, ask, held):
        return _refused("asked_differently")        # it goes already, with what was said first
    else:
        return {"step": held["step"], "try": held["try"], "state": held["state"], "send": []}
    send = []
    # Always in the same order: two chains that bring the same checkouts never wait for each other.
    for shared in sorted({entry["shared"] for entry in ask["files"].values() if entry.get("shared")}):
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"run_chain:{tenant}:{shared}",))
    for name, entry in ask["files"].items():
        if name in there:
            key, kept = there[name], now
        else:
            key, kept = _place(conn, tenant, ask["start"], entry, now)
        conn.execute("INSERT INTO run_chain_file (tenant_id, start_key, step, name, way, object_key, kept_at) VALUES (%s, %s, %s, %s, 'in', %s, %s)",
                     (tenant, ask["start"], ask["step"], name, key, kept))
        if kept is None:
            send.append(name)
    if send:
        _grant(conn, tenant, held, "ask", ask, now)
    else:
        _ready(conn, tenant, by, held, now)
    return {"step": held["step"], "try": held["try"], "state": held["state"], "send": send}


def _asked_same(conn, tenant: str, ask: dict, held: dict) -> bool:
    if (held["place"], held["then_step"], held["else_step"], _json(held["words"])) != (ask["place"], ask["then"], ask["else"], _json(ask["words"])):
        return False
    there = {name: found for name, *found in conn.execute(
        "SELECT f.name, o.object_key, o.sha256, o.bytes, o.shared, f.kept_at FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) "
        "WHERE f.tenant_id = %s AND f.start_key = %s AND f.step = %s AND f.way = 'in' AND o.deleted_at IS NULL", (tenant, ask["start"], ask["step"])).fetchall()}
    if set(there) != set(ask["files"]):
        return False
    for name, entry in ask["files"].items():
        key, sha, size, shared, kept = there[name]
        if "from" in entry:
            same = _here(conn, tenant, ask["start"], *entry["from"].split("/")) == key
        else:       # a checkout that is there is the same one, however either was packed
            same = (sha, size) == (entry["sha256"], entry["bytes"]) or (kept is not None and shared is not None and shared == entry.get("shared"))
        if not same:
            return False
    return True


def _here(conn, tenant: str, start: str, step: str, way: str, name: str) -> str | None:
    """The object of a file this chain already has."""
    found = conn.execute("SELECT f.object_key FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) WHERE f.tenant_id = %s "
                         "AND f.start_key = %s AND f.step = %s AND f.way = %s AND f.name = %s AND f.kept_at IS NOT NULL AND o.deleted_at IS NULL",
                         (tenant, start, step, way, name)).fetchone()
    return found[0] if found else None


def _place(conn, tenant: str, start: str, entry: dict, now) -> tuple:
    """(object key, when it was stored or None) for a file that is to be there. A checkout another chain already
    brought (`shared`) is taken as it is."""
    shared = entry.get("shared")
    if shared:
        found = conn.execute("SELECT object_key, stored_at FROM run_chain_object WHERE tenant_id = %s AND shared = %s AND stored_at > %s AND deleted_at IS NULL",
                             (tenant, shared, now - KEEP_MOST / 2)).fetchone()
        if found:
            return found
    return _object(conn, tenant, start, entry["sha256"], entry["bytes"], shared, now), None


def _object(conn, tenant: str, start: str, sha: str, size: int, shared, now) -> str:
    # A name of its own, every time: one that is being deleted, or was, is never used again.
    key = f"{tenant}/{'shared/' + shared if shared else start}/{secrets.token_hex(8)}/{sha}"
    conn.execute("INSERT INTO run_chain_object (tenant_id, object_key, sha256, bytes, shared, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
                 (tenant, key, sha, size, shared, now))
    return key


def _ready(conn, tenant: str, by: dict | None, row: dict, now) -> None:
    """Every file is in: the step may start, and whoever asked for it is done."""
    _set(conn, tenant, row, state="ready", look_at=now)
    conn.execute("DELETE FROM run_chain_grant WHERE tenant_id = %s AND start_key = %s AND step = %s AND kind = 'ask'", (tenant, row["start_key"], row["step"]))
    if by is not None and by["state"] in ("started", "claimed"):
        _set(conn, tenant, by, state="result", settled_at=now)


def _due(conn, tenant: str, states: tuple, most: int, now) -> list:
    """Rows of these states whose time has come, held. The chain first, then its step, as everywhere else: a chain
    another ask holds is left for the next look."""
    found = []
    for start, step in conn.execute("SELECT start_key, step FROM run_chain_step WHERE tenant_id = %s AND state = ANY(%s) AND look_at <= %s "
                                    "AND state IN ('ready', 'started', 'claimed') ORDER BY look_at, start_key LIMIT %s",
                                    (tenant, list(states), now, most)).fetchall():
        chain = conn.execute("SELECT home, kind, words FROM run_chain WHERE tenant_id = %s AND start_key = %s AND state = 'open' FOR UPDATE SKIP LOCKED", (tenant, start)).fetchone()
        if chain:
            row = {**_step(conn, tenant, start, step), "home": chain[0], "kind": chain[1], **_machine(chain[2])}
            if row["state"] in states and row["look_at"] <= now:
                found.append(row)
    return found


def _named(row: dict) -> dict:
    return {"start": row["start_key"], "step": row["step"], "try": row["try"], "turn": row["turn"], "place": row["place"], "home": row["home"], "kind": row["kind"], **_machine(row)}


def _take(conn, tenant, ask, now) -> dict:
    rows = _due(conn, tenant, ("ready",), ask["most"], now)
    for row in list(rows):
        if conn.execute("SELECT 1 FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) WHERE f.tenant_id = %s AND f.start_key = %s "
                        "AND f.step = %s AND f.way = 'in' AND o.deleted_at IS NOT NULL", (tenant, row["start_key"], row["step"])).fetchone():
            _fail(conn, tenant, {}, row, "waited so long that its files were deleted", now)
            rows.remove(row)
            continue
        _set(conn, tenant, row, state="started", turn=row["turn"] + 1, started_at=now, look_at=now + LOST, run_id=None, pod=None, registered_at=None, claimed_at=None, waits_for=None)
    return {"steps": [_named(row) for row in rows]}


def _sent(conn, tenant, ask, now) -> dict:
    chain = _chain(conn, tenant, ask["start"])
    row = _step(conn, tenant, ask["start"], ask["step"]) if chain else None
    if row is None:
        return _refused("unknown")
    if row["run_id"] == ask["run"] and row["try"] == ask["try"]:
        return {"result": "same"}
    if (row["try"], row["turn"], row["state"]) != (ask["try"], ask["turn"], "started"):
        return _refused("old_try")
    if row["run_id"] is not None:
        return _refused("another_run")
    held = conn.execute("INSERT INTO run_chain_run (tenant_id, run_id, repository, workflow, start_key, step, try, name, about, proved, at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, run_id) DO NOTHING RETURNING run_id",
                        (tenant, ask["run"], ask["repository"], ask["workflow"], ask["start"], ask["step"], ask["try"], chain["name"],
                         _json(_about(chain["words"])), ask["proved"], now)).fetchone()
    if held is None:
        return _refused("another_start")          # that run was started for something else: said once, for good
    _set(conn, tenant, row, run_id=ask["run"], look_at=now + LOOK)      # `held_since` stays until a job takes it: one clock for no start and no runner
    return {"result": "kept"}


def _unsent(conn, tenant, ask, now) -> dict:
    chain = _chain(conn, tenant, ask["start"])
    row = _step(conn, tenant, ask["start"], ask["step"]) if chain else None
    if row is None or row["try"] != ask["try"] or row["turn"] != ask["turn"] or row["state"] != "started" or row["run_id"] is not None:
        return _refused("old_try")
    since = row["held_since"] or row["started_at"] or now          # as `_ended`: the answer may have been long in coming
    if now - since > HELD_MOST:
        _fail(conn, tenant, chain, row, f"could not be started for 6 hours: {ask['why']}", now)
        return {"result": "failed"}
    _set(conn, tenant, row, state="ready", held_since=since, look_at=now + timedelta(seconds=ask["seconds"]), why=ask["why"])
    return {"result": "waits"}


# ------------------------------------------------------------- what got lost

def _watch(conn, tenant, ask, now) -> dict:
    rows = _due(conn, tenant, ("started", "claimed"), ask["most"], now)
    for row in rows:                # looked at again even when this answer is lost
        _set(conn, tenant, row, look_at=now + LOST)
    # `earlier`: the runs this same try had before it waited. Who looks for a lost run by its inputs must not take one of them for it.
    return {"steps": [{**_named(row), "run": row["run_id"], "state": row["state"], "started_at": _iso(row["started_at"]),
                       "earlier": [] if row["run_id"] else [run for (run,) in conn.execute(
                           "SELECT run_id FROM run_chain_run WHERE tenant_id = %s AND start_key = %s AND step = %s AND try = %s",
                           (tenant, row["start_key"], row["step"], row["try"])).fetchall()]} for row in rows]}


def _look(conn, tenant, ask, now) -> dict:
    _chain(conn, tenant, ask["start"])
    row = _step(conn, tenant, ask["start"], ask["step"])
    if row is None or (row["try"], row["turn"]) != (ask["try"], ask["turn"]) or row["state"] not in ("started", "claimed"):
        return _refused("old_try")
    _set(conn, tenant, row, look_at=now + timedelta(seconds=ask["seconds"]))
    return {"result": "waits"}


def _ended(conn, tenant, ask, now) -> dict:
    chain = _chain(conn, tenant, ask["start"])
    row = _step(conn, tenant, ask["start"], ask["step"]) if chain else None
    if row is None or row["try"] != ask["try"] or row["state"] not in ("started", "claimed") or row["run_id"] != ask["run"] or chain["state"] != "open":
        return _refused("old_try")
    if row["state"] == "started":
        # No job took it: there was no runner in time, or the run fell before it. The same try again, a little later each
        # time: a full room costs a ticket nothing but time, and `show` says since when.
        # The last start may come at the end of the six hours, and counts if its job begins.
        since = row["held_since"] or row["started_at"] or now
        if now - since > HELD_MOST:
            _fail(conn, tenant, chain, row, f"no job of it began for 6 hours: {ask['why']}", now)
            return {"result": "failed"}
        _end_grants(conn, tenant, row)
        _set(conn, tenant, row, state="ready", unbegun=row["unbegun"] + 1, held_since=since, run_id=None, registered_at=None, why=ask["why"],
             look_at=now + min(row["unbegun"] + 1, MOST_UNBEGUN_WAIT) * UNBEGUN_WAIT)
        return {"result": "again", "try": row["try"]}
    if row["try"] >= TRIES:
        _fail(conn, tenant, chain, row, f"{TRIES} tries: {ask['why']}", now)
        return {"result": "failed"}
    _end_grants(conn, tenant, row)
    # What this try left is not the next one's: its result begins anew.
    conn.execute("DELETE FROM run_chain_file WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = 'out'", (tenant, row["start_key"], row["step"]))
    _set(conn, tenant, row, **{"try": row["try"] + 1}, state="ready", unbegun=0, held_since=None, run_id=None, pod=None, registered_at=None, claimed_at=None, look_at=now, why=ask["why"])
    return {"result": "again", "try": row["try"]}


# ------------------------------------------------------------- the runs' side

def _register(conn, tenant, ask, now) -> dict:
    chain, row, why = _mine(conn, tenant, ask)
    if row is not None and row["place"] != "room":
        return _refused("another_step")
    if why:
        return _refused(why)
    if row["state"] == "claimed":
        return _refused("claimed_before")
    if row["registered_at"] is None:            # said again, it moves nothing: the broker looks at the run when it was going to
        _set(conn, tenant, row, registered_at=now)
    return {"result": "registered", "kind": chain["kind"], "words": row["words"], **_machine(chain["words"])}


def _open(conn, tenant, ask, now) -> dict:
    chain, row, why = _mine(conn, tenant, ask)
    if row is not None and row["place"] != "home":
        return _refused("another_step")
    if why:
        return _refused(why)
    if row["state"] == "started":
        _set(conn, tenant, row, state="claimed", registered_at=now, claimed_at=now, look_at=now + LOOK)
    _grant(conn, tenant, row, "open", ask, now)
    files, steps, failed = _files_of(conn, tenant, ask["start"]), {}, None
    for other in conn.execute(_PICK + "start_key = %s ORDER BY created_at, step", (tenant, ask["start"])).fetchall():
        other = dict(zip(_COLUMNS, other))
        steps[other["step"]] = {"state": other["state"], "try": other["try"], "run": other["run_id"], "words": other["words"], "asked_by": other["asked_by"],
                                "why": other["why"] if other["state"] == "failed" or other["end_said"] else None, "files": files.get(other["step"], {"in": {}, "out": {}})}
        if other["state"] == "failed" and other["why"] != GIVEN_UP:         # that says only that its asker is done; the asker's own row says why
            failed = {"step": other["step"], "why": other["why"]}
    return {"kind": chain["kind"], "name": chain["name"], "words": chain["words"], "failed": failed, "waited_seconds": int((now - row["waiting_since"]).total_seconds()) if row["waiting_since"] else 0, "steps": steps}


def _claim(conn, tenant, ask, now) -> dict:
    _chain_row, row, why = _mine(conn, tenant, ask)
    if row is not None and row["place"] != "room":
        return _refused("another_step")
    if why:
        return _refused(why)
    # The same pod's same ask again (its answer was lost on the way to the broker) finds what it was given.
    again = row["state"] == "claimed" and row["pod"] == ask["pod"] and conn.execute(
        "SELECT 1 FROM run_chain_grant WHERE tenant_id = %s AND grant_hash = %s AND start_key = %s AND step = %s AND try = %s AND kind = 'claim'",
        (tenant, ask["grant"], row["start_key"], row["step"], row["try"])).fetchone() is not None
    if not again and (row["state"] != "started" or row["registered_at"] is None):
        return _refused("claimed_before" if row["state"] == "claimed" else "not_registered")
    if not again:
        _set(conn, tenant, row, state="claimed", claimed_at=now, pod=ask["pod"], look_at=now + LOOK)
        _grant(conn, tenant, row, "claim", ask, now)
    return {"result": "claimed", "in": _files_of(conn, tenant, ask["start"], ask["step"]).get(ask["step"], {"in": {}})["in"]}


def _end(conn, tenant, ask, now) -> dict:
    chain, row, why = _mine(conn, tenant, ask)
    if row is not None and row["place"] != "home":
        return _refused("another_step")
    said = hashlib.sha256(_json([ask["to"], ask["why"], ask["next"], *([] if ask["words"] is None else [ask["words"]]),
                                 *([] if ask["keep"] is None else [{"keep": ask["keep"]}])]).encode()).hexdigest()
    if why == "over" and row["end_said"] == said:
        return {"result": "same"}               # and only the same: another end, or one after a step was asked for, never took place
    if why:
        return _refused(why)
    if ask["to"] == "over":
        if ask["words"] is not None:
            return _refused("no_step_after")
        # Which steps may close their chain is the broker's table; one that asked for a next step never.
        if conn.execute("SELECT 1 FROM run_chain_step WHERE tenant_id = %s AND start_key = %s AND asked_by = %s AND step <> %s",
                        (tenant, ask["start"], row["step"], row["step"])).fetchone():
            return _refused("asked_for_more")
        if ask["next"]:
            again = ask["next"]
            if again["start"] == ask["start"] or _json(_about(again["words"])) != _json(_about(chain["words"])):
                return _refused("another_ticket")
            begun = _begin(conn, tenant, {**again, "home": chain["home"], "kind": chain["kind"]}, now)
            if "refused" in begun:
                return begun
            if _chain(conn, tenant, again["start"])["state"] != "open":
                return _refused("asked_differently")        # that round was there before and is over: this one would end with none to follow
        _set(conn, tenant, row, state="result", settled_at=now, why=ask["why"], end_said=said)
        _over(conn, tenant, ask["start"], "over", ask["why"], now)
        if not ask["keep"]:
            return {"result": "over"}
        kept = _keep(conn, tenant, chain, ask["start"], ask["keep"], now)
        if not kept["kept"]:
            conn.execute("UPDATE run_chain SET not_kept = %s WHERE tenant_id = %s AND start_key = %s", (kept["why"], tenant, ask["start"]))
        return {"result": "over", "keep": kept}
    if not row["else_step"] or ask["next"] or ask["keep"]:
        return _refused("the_last_step")
    # Asked for a step whose files never came: that step is given up, or it would wait for ever.
    _end_grants(conn, tenant, row, "open")      # which reads nothing any more, and lets this be said again
    _give_up(conn, tenant, row, now)
    _set(conn, tenant, row, state="result", settled_at=now, why=ask["why"], end_said=said)
    _next(conn, tenant, chain, row, row["else_step"], now, ask["words"])
    return {"result": "stopped"}


# ------------------------------------------------------------- kept work

def _drop_keeps(conn, tenant: str, now, where: str, *values) -> list:
    """The kept work of the chains `where` names is given to nobody from here on; the next sweep names it to the broker."""
    gone = [r[0] for r in conn.execute(f"UPDATE run_chain SET keep_until = %s WHERE tenant_id = %s AND keep_until > %s AND {where} RETURNING start_key",
                                       (now, tenant, now, *values)).fetchall()]
    # A copy that may be under way goes with the sweep, once it can't come any more.
    conn.execute("UPDATE run_chain_object SET deleted_at = %s WHERE tenant_id = %s AND kept_for = ANY(%s) AND stored_at IS NOT NULL AND deleted_at IS NULL", (now, tenant, gone))
    return gone


def _keep(conn, tenant: str, chain: dict, start: str, steps: list, now) -> dict:
    """What `steps` left stays for the ticket's next round: a copy, for the broker to make, and until then the files as
    they are. In place of an earlier one of the same ticket. Not at all when it is too large, or all of them would be."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"run_chain:{tenant}:keep",))
    about = _about(chain["words"])
    found = conn.execute("SELECT o.object_key, o.sha256, o.bytes FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) WHERE f.tenant_id = %s "
                         "AND f.start_key = %s AND f.step = ANY(%s) AND f.way = 'out' AND f.kept_at IS NOT NULL AND o.deleted_at IS NULL", (tenant, start, steps)).fetchall()
    size = sum(r[2] for r in found)
    if not found or not _names_ticket(about):
        return {"kept": False, "why": "no_result" if not found else "no_ticket", "bytes": size}
    if size > KEEP_ONE:
        return {"kept": False, "why": "too_big", "bytes": size, "limit": KEEP_ONE}
    before = [r[0] for r in conn.execute("SELECT start_key FROM run_chain WHERE tenant_id = %s AND home = %s AND keep_until > %s AND words->'repo' = %s::jsonb "
                                         "AND words->'issue' IS NOT DISTINCT FROM %s::jsonb AND words->'subject' IS NOT DISTINCT FROM %s::jsonb",
                                         (tenant, chain["home"], now, *(_json(about[k]) if k in about else None for k in ("repo", "issue", "subject")))).fetchall()]
    others = conn.execute("SELECT coalesce(sum(bytes), 0) FROM run_chain_object WHERE tenant_id = %s AND kept_for IS NOT NULL AND deleted_at IS NULL AND kept_for <> ALL(%s)",
                          (tenant, before)).fetchone()[0]
    if others + size > KEEP_ALL:
        return {"kept": False, "why": "no_room", "bytes": size, "limit": KEEP_ALL}
    _drop_keeps(conn, tenant, now, "start_key = ANY(%s)", before)
    until = now + KEEP_WORK
    conn.execute("UPDATE run_chain SET keep_until = %s WHERE tenant_id = %s AND start_key = %s", (until, tenant, start))
    for key, sha, one in found:
        conn.execute("INSERT INTO run_chain_object (tenant_id, object_key, sha256, bytes, created_at, kept_for, copy_of) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (tenant, f"kept/{tenant}/{start}/{secrets.token_hex(8)}/{sha}", sha, one, now, start, key))
    return {"kept": True, "until": _iso(until), "bytes": size}


_STILL_KEPT = ("EXISTS (SELECT 1 FROM run_chain k WHERE k.tenant_id = o.tenant_id AND k.start_key = o.kept_for AND k.keep_until > %(now)s)")


def _copies(conn, tenant, ask, now) -> dict:
    """The copies to make, for as long as there is something to copy; `lost`: the chains whose files were gone before."""
    lost = [r[0] for r in conn.execute("SELECT DISTINCT o.kept_for FROM run_chain_object o JOIN run_chain_object s ON s.tenant_id = o.tenant_id AND s.object_key = o.copy_of "
                                       "WHERE o.tenant_id = %(t)s AND o.stored_at IS NULL AND o.deleted_at IS NULL AND s.deleted_at IS NOT NULL AND " + _STILL_KEPT,
                                       {"t": tenant, "now": now}).fetchall()]
    _drop_keeps(conn, tenant, now, "start_key = ANY(%s)", lost)
    conn.execute("UPDATE run_chain SET not_kept = 'never_copied' WHERE tenant_id = %s AND start_key = ANY(%s)", (tenant, lost))
    rows = conn.execute("UPDATE run_chain_object o SET put_at = %(now)s FROM run_chain_object s WHERE s.tenant_id = o.tenant_id AND s.object_key = o.copy_of "
                        "AND s.deleted_at IS NULL AND o.tenant_id = %(t)s AND o.object_key IN (SELECT object_key FROM run_chain_object WHERE tenant_id = %(t)s "
                        "AND kept_for IS NOT NULL AND stored_at IS NULL AND deleted_at IS NULL ORDER BY put_at NULLS FIRST, created_at LIMIT %(most)s) AND " + _STILL_KEPT
                        + " RETURNING o.copy_of, o.object_key, o.bytes, o.sha256", {"t": tenant, "now": now, "most": ask["most"]}).fetchall()
    return {"copies": [{"from": r[0], "to": r[1], "bytes": r[2], "sha256": r[3]} for r in rows], "lost": lost}


def _copied(conn, tenant, ask, now) -> dict:
    """The copy is there: the chain's file is that one from now on, and the first goes as every result does."""
    row = conn.execute("UPDATE run_chain_object SET stored_at = coalesce(stored_at, %s) WHERE tenant_id = %s AND object_key = %s AND kept_for IS NOT NULL AND deleted_at IS NULL "
                       "RETURNING kept_for, copy_of", (now, tenant, ask["key"])).fetchone()
    if row is None:
        return _refused("no_such_file")
    conn.execute("UPDATE run_chain_file SET object_key = %s WHERE tenant_id = %s AND start_key = %s AND way = 'out' AND object_key = %s", (ask["key"], tenant, row[0], row[1]))
    return {"result": "kept"}


def _keeps(conn, tenant, ask, now) -> dict:
    return {"keeps": [{"start": start, "name": name, "about": _about(words), "at": _iso(over), "until": _iso(until), "bytes": int(size)} for start, name, words, over, until, size in conn.execute(
        "SELECT c.start_key, c.name, c.words, c.over_at, c.keep_until, (SELECT coalesce(sum(o.bytes), 0) FROM run_chain_object o WHERE o.tenant_id = c.tenant_id "
        "AND o.kept_for = c.start_key AND o.deleted_at IS NULL) FROM run_chain c WHERE c.tenant_id = %s AND c.home = %s AND c.keep_until > %s ORDER BY c.keep_until, c.start_key",
        (tenant, ask["home"], now)).fetchall()]}


def _letgo(conn, tenant, ask, now) -> dict:
    """The ticket's work landed, or it closed: its kept work has no next round."""
    if (ask["starts"] is None) == (ask["ticket"] is None) or (ask["home"] is None) != (ask["starts"] is None):
        return _refused("not_one")
    if ask["starts"] is not None:
        return {"gone": _drop_keeps(conn, tenant, now, "home = %s AND start_key = ANY(%s)", ask["home"], ask["starts"])}
    return {"gone": _drop_keeps(conn, tenant, now, "words->>'repo' = %s AND words->>'issue' = %s", ask["ticket"]["repo"], ask["ticket"]["issue"])}


def _wait(conn, tenant, ask, now) -> dict:
    chain, row, why = _mine(conn, tenant, ask)
    if row is not None and row["place"] != "home":
        return _refused("another_step")
    if why:
        return _refused(why)
    if conn.execute("SELECT 1 FROM run_chain_step WHERE tenant_id = %s AND start_key = %s AND asked_by = %s", (tenant, ask["start"], row["step"])).fetchone():
        return _refused("asked_for_more")
    since = row["waiting_since"] or now
    if now - since > WAIT_MOST:
        return _refused("waited_long")          # the run decides without it
    _end_grants(conn, tenant, row)
    _set(conn, tenant, row, state="ready", run_id=None, registered_at=None, claimed_at=None, unbegun=0, held_since=None, waits_for=ask["for"], waiting_since=since,
         look_at=min(now + timedelta(seconds=ask["seconds"]), since + WAIT_MOST))
    return {"result": "waits"}


def _woke(conn, tenant, ask, now) -> dict:
    # Only sooner, never later: who missed the word is started at its time all the same.
    return {"woken": conn.execute("UPDATE run_chain_step SET look_at = %s WHERE tenant_id = %s AND waits_for = %s AND state = 'ready' AND look_at > %s",
                                  (now, tenant, ask["for"], now)).rowcount}


# ------------------------------------------------------------------ the files

def _holder(conn, tenant: str, ask: dict, now) -> tuple:
    """(the grant with its row, None), or (None, why). The chain is held first."""
    look = "SELECT start_key, step, try, kind, reads, puts FROM run_chain_grant WHERE tenant_id = %s AND grant_hash = %s AND until > %s"
    found = conn.execute(look, (tenant, ask["grant"], now)).fetchone()
    if found is None:
        return None, "no_grant"
    _chain(conn, tenant, found[0])
    found = conn.execute(look, (tenant, ask["grant"], now)).fetchone()      # as it is now that the chain is held
    if found is None:
        return None, "no_grant"
    grant = dict(zip(("start_key", "step", "try", "kind", "reads", "puts"), found))
    grant["row"] = _step(conn, tenant, grant["start_key"], grant["step"])
    if grant["row"]["try"] != grant["try"]:
        return None, "no_grant"
    return grant, None


def _holder_of(conn, tenant, ask, now) -> dict:
    grant, why = _holder(conn, tenant, ask, now)
    if grant is None:
        return _refused(why)
    row = grant["row"]
    if grant["kind"] != "open" or row["place"] != "home" or row["run_id"] is None:
        return _refused("no_grant")
    return {"start": grant["start_key"], "step": grant["step"], "try": grant["try"], "run": row["run_id"], "on": _goes_on(conn, tenant, grant)}


def _goes_on(conn, tenant: str, grant: dict) -> bool:
    return grant["row"]["state"] in ("started", "claimed") and _chain(conn, tenant, grant["start_key"])["state"] == "open"


def _kept_before(conn, tenant: str, ask: dict) -> tuple:
    """(the step's row, the way, key, sha256, bytes, whose it was: (the run that brought it, when)) of a file this grant brought already; the grant itself may be gone with it."""
    found = conn.execute("SELECT f.start_key, f.way, o.object_key, o.sha256, o.bytes, f.run_id, f.kept_at FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) "
                         "WHERE f.tenant_id = %s AND f.kept_by = %s AND f.step = %s AND f.name = %s", (tenant, ask["grant"], ask["step"], ask["name"])).fetchone()
    if found is None or found[3] != ask["sha256"]:
        return None, "", "", "", 0, (None, None)
    return _step(conn, tenant, found[0], ask["step"]), *found[1:5], found[5:]


def _file(conn, tenant, ask, now) -> dict:
    grant, why = _holder(conn, tenant, ask, now)
    if grant is None:
        return _refused(why)
    if grant["kind"] in ("open", "earlier") and not _goes_on(conn, tenant, grant):
        return _refused("no_grant")             # a home run reads until its step is done, and no longer
    if grant["kind"] == "ask" or (grant["kind"] == "claim" and (ask["step"], ask["way"]) != (grant["step"], "in")) or (grant["kind"] == "earlier" and ask["way"] != "out"):
        return _refused("not_yours")
    row = conn.execute("SELECT o.object_key, o.sha256, o.bytes, f.kept_at, o.deleted_at FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) "
                       "WHERE f.tenant_id = %s AND f.start_key = %s AND f.step = %s AND f.way = %s AND f.name = %s",
                       (tenant, grant["reads"], ask["step"], ask["way"], ask["name"])).fetchone()
    if row is None or row[3] is None or row[4] is not None:
        return _refused("no_such_file")
    return {"key": row[0], "sha256": row[1], "bytes": row[2]}


def _put(conn, tenant, ask, now) -> dict:
    grant, why = _holder(conn, tenant, ask, now)
    if grant is None:
        row, way, key, _sha, size, _run = _kept_before(conn, tenant, ask)
        return {"key": key, "kept": True, "way": way} if row is not None and size == ask["bytes"] else _refused(why)
    if grant["kind"] not in ("ask", "claim") or ask["step"] != grant["step"]:
        return _refused("not_yours")
    if grant["puts"] >= MOST_PUTS:
        return _refused("too_many")
    way = "in" if grant["kind"] == "ask" else "out"
    held = conn.execute("SELECT o.object_key, o.sha256, o.bytes, f.kept_at, o.deleted_at FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) "
                        "WHERE f.tenant_id = %s AND f.start_key = %s AND f.step = %s AND f.way = %s AND f.name = %s",
                        (tenant, grant["start_key"], grant["step"], way, ask["name"])).fetchone()
    if held is not None and held[4] is not None:
        return _refused("no_such_file")         # deleted already: nobody would delete what came now
    if held is not None and (held[1], held[2]) == (ask["sha256"], ask["bytes"]):
        key, kept = held[0], held[3]
    elif way == "in" or (held is not None and held[3] is not None):
        return _refused("other_bytes" if held is not None else "not_yours")
    else:
        # A result's name is free until its bytes are there.
        if conn.execute("SELECT count(*) FROM run_chain_file WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = 'out' AND name <> %s",
                        (tenant, grant["start_key"], grant["step"], ask["name"])).fetchone()[0] >= MOST_FILES:
            return _refused("too_many")
        key, kept = _object(conn, tenant, grant["start_key"], ask["sha256"], ask["bytes"], None, now), None
        conn.execute("INSERT INTO run_chain_file (tenant_id, start_key, step, name, way, object_key) VALUES (%s, %s, %s, %s, 'out', %s) "
                     "ON CONFLICT (tenant_id, start_key, step, way, name) DO UPDATE SET object_key = EXCLUDED.object_key, kept_at = NULL",
                     (tenant, grant["start_key"], grant["step"], ask["name"], key))
    # Said in one statement: from here the sweep leaves it alone, or it was faster and nothing is taken.
    if conn.execute("UPDATE run_chain_object SET put_at = %s WHERE tenant_id = %s AND object_key = %s AND deleted_at IS NULL", (now, tenant, key)).rowcount != 1:
        return _refused("no_such_file")
    conn.execute("UPDATE run_chain_grant SET puts = puts + 1 WHERE tenant_id = %s AND grant_hash = %s", (tenant, ask["grant"]))
    return {"key": key, "kept": kept is not None, "way": way}


def _kept(conn, tenant, ask, now) -> dict:
    grant, why = _holder(conn, tenant, ask, now)
    if grant is None:
        row, way, key, _sha, _bytes, (run, at) = _kept_before(conn, tenant, ask)
        if row is None or key != ask["key"]:
            return _refused(why)
        # The file that completed something came in the very moment that was settled; no other one says so.
        by = _step(conn, tenant, row["start_key"], row["asked_by"]) if way == "in" else row
        ended = (by["state"], by["run_id"], by["settled_at"], by["end_said"]) == ("result", run, at, None)
        return {"result": "kept", "state": row["state"], "done": {"run": run, "step": by["step"]} if ended else None}
    if grant["kind"] not in ("ask", "claim") or ask["step"] != grant["step"]:
        return _refused("not_yours")
    row, way = grant["row"], "in" if grant["kind"] == "ask" else "out"
    by = _step(conn, tenant, grant["start_key"], row["asked_by"]) if way == "in" else row
    found = conn.execute("SELECT f.object_key, o.shared FROM run_chain_file f JOIN run_chain_object o USING (tenant_id, object_key) WHERE f.tenant_id = %s "
                         "AND f.start_key = %s AND f.step = %s AND f.way = %s AND f.name = %s AND f.object_key = %s AND o.sha256 = %s AND o.deleted_at IS NULL",
                         (tenant, grant["start_key"], grant["step"], way, ask["name"], ask["key"], ask["sha256"])).fetchone()
    if found is None:
        return _refused("other_bytes")
    key, shared = found
    if shared:
        # Two chains brought the same checkout at once: the second keeps its own, for itself alone.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"run_chain:{tenant}:{shared}",))
        if conn.execute("SELECT 1 FROM run_chain_object WHERE tenant_id = %s AND shared = %s AND stored_at IS NOT NULL AND deleted_at IS NULL AND object_key <> %s",
                        (tenant, shared, key)).fetchone():
            conn.execute("UPDATE run_chain_object SET shared = NULL WHERE tenant_id = %s AND object_key = %s", (tenant, key))
    conn.execute("UPDATE run_chain_object SET stored_at = coalesce(stored_at, %s) WHERE tenant_id = %s AND object_key = %s", (now, tenant, key))
    conn.execute("UPDATE run_chain_file SET kept_at = coalesce(kept_at, %s), run_id = %s, pod = %s, kept_by = %s WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = %s "
                 "AND name = %s", (now, by["run_id"], row["pod"] if way == "out" else None, ask["grant"], tenant, grant["start_key"], grant["step"], way, ask["name"]))
    if way == "in":
        left = conn.execute("SELECT count(*) FROM run_chain_file WHERE tenant_id = %s AND start_key = %s AND step = %s AND way = 'in' AND kept_at IS NULL",
                            (tenant, grant["start_key"], grant["step"])).fetchone()[0]
        done = None
        if not left and row["state"] == "asked":
            _ready(conn, tenant, by, row, now)
            done = {"run": by["run_id"], "step": by["step"]}
        return {"result": "kept", "state": row["state"], "done": done}
    if ask["name"] == "out" and row["state"] == "claimed":
        # `out` is the whole result: the step is done, its grant ends, and the next one is ready, all at once.
        _set(conn, tenant, row, state="result", settled_at=now)
        _end_grants(conn, tenant, row)
        _next(conn, tenant, _chain(conn, tenant, grant["start_key"]), row, row["then_step"], now)
        return {"result": "kept", "state": "result", "done": {"run": row["run_id"], "step": row["step"]}}
    return {"result": "kept", "state": row["state"], "done": None}


def _earlier(conn, tenant, ask, now) -> dict:
    """A grant to read an earlier chain's results, for a home run going on with the same work. Which one that is, the home
    run knows, by its start or by a run's number; here it must be an ended one of the same control repository and ticket."""
    chain, row, why = _mine(conn, tenant, ask)
    if why or row["place"] != "home":
        return _refused(why or "another_step")
    earlier = ask["earlier"]
    # Held until the grant is written: the sweep forgets a chain first and its grants after, so it finds this one.
    # Its ticket is read from the chain itself: a key whose chain was forgotten may be another ticket's now.
    if START_RE.fullmatch(earlier):
        found, named = conn.execute("SELECT start_key, words FROM run_chain WHERE tenant_id = %s AND start_key = %s AND home = %s AND state <> 'open' FOR SHARE",
                                    (tenant, earlier, chain["home"])).fetchone(), {}
    else:                                       # a home run's number: of the chain that was there when it was started, so one that took its key later is not it
        found = conn.execute("SELECT c.start_key, c.words FROM run_chain_run r JOIN run_chain c USING (tenant_id, start_key) WHERE r.tenant_id = %s AND r.run_id = %s "
                             "AND r.repository = %s AND r.at >= c.created_at AND c.home = r.repository AND c.state <> 'open' FOR SHARE OF c",
                             (tenant, earlier, chain["home"])).fetchone()
        named = {"start": found[0]} if found else {}
    about = _about(chain["words"])
    # Words that name no ticket are no ticket's: two such chains have nothing in common.
    if found is None or not _names_ticket(about) or _json(_about(found[1])) != _json(about):
        return _refused("unknown")
    earlier = found[0]
    _grant(conn, tenant, row, "earlier", ask, now, earlier)
    return {**named, "files": {step: files["out"] for step, files in _files_of(conn, tenant, earlier).items() if files["out"]}}


# ------------------------------------------------------------- what is thrown away

def _sweep(conn, tenant, ask, now) -> dict:
    """The objects nobody needs any more, for the broker to delete in the storage; it says so then (`swept`), and is
    told of them again until it has."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"run_chain:{tenant}:sweep",))
    # Given to nobody from here on, before a byte is deleted.
    conn.execute(
        "UPDATE run_chain_object SET deleted_at = %(now)s WHERE tenant_id = %(t)s AND object_key IN (SELECT o.object_key FROM run_chain_object o "
        "WHERE o.tenant_id = %(t)s AND o.deleted_at IS NULL AND (o.put_at IS NULL OR o.put_at < %(way)s OR (o.kept_for IS NOT NULL AND o.stored_at IS NOT NULL)) "
        "AND CASE WHEN o.kept_for IS NOT NULL THEN NOT " + _STILL_KEPT + " ELSE (o.created_at < %(most)s OR (o.created_at < %(in)s AND NOT EXISTS ("
        "SELECT 1 FROM run_chain_file f JOIN run_chain c USING (tenant_id, start_key) WHERE f.tenant_id = o.tenant_id AND f.object_key = o.object_key "
        "AND (c.over_at IS NULL OR c.over_at > CASE WHEN f.way = 'in' THEN %(in)s ELSE %(out)s END)))) END ORDER BY o.created_at LIMIT %(limit)s) "
        "AND deleted_at IS NULL AND (put_at IS NULL OR put_at < %(way)s OR (kept_for IS NOT NULL AND stored_at IS NOT NULL))",          # read again once the row is ours: a put may have come first
        {"now": now, "t": tenant, "way": now - ON_ITS_WAY, "most": now - KEEP_MOST, "in": now - KEEP_IN, "out": now - KEEP_OUT, "limit": ask["most"]})
    keys = [r[0] for r in conn.execute("SELECT object_key FROM run_chain_object WHERE tenant_id = %s AND deleted_at IS NOT NULL AND dropped_at IS NULL "
                                       "ORDER BY coalesce(told_at, deleted_at), object_key LIMIT %s", (tenant, ask["most"])).fetchall()]
    # Whichever waits longest first, told of or not: neither a few the storage won't delete nor what is new keeps the others waiting.
    conn.execute("UPDATE run_chain_object SET told_at = %s WHERE tenant_id = %s AND object_key = ANY(%s)", (now, tenant, keys))
    gone = conn.execute("DELETE FROM run_chain WHERE tenant_id = %s AND over_at < %s", (tenant, now - FORGET)).rowcount
    # A forgotten chain's results are nobody's to read, whoever takes its key next.
    conn.execute("DELETE FROM run_chain_grant g WHERE g.tenant_id = %s AND (g.until < %s OR NOT EXISTS (SELECT 1 FROM run_chain c WHERE c.tenant_id = g.tenant_id "
                 "AND c.start_key = g.reads))", (tenant, now))
    conn.execute("DELETE FROM run_chain_object o WHERE o.tenant_id = %s AND o.dropped_at IS NOT NULL AND NOT EXISTS "
                 "(SELECT 1 FROM run_chain_file f WHERE f.tenant_id = o.tenant_id AND f.object_key = o.object_key)", (tenant,))
    return {"keys": keys, "forgotten": gone}


def _swept(conn, tenant, ask, now) -> dict:
    # The row stays while a file names it (`show` and `open` then say the file is gone); its name is never used again.
    return {"dropped": conn.execute("UPDATE run_chain_object SET dropped_at = %s WHERE tenant_id = %s AND object_key = ANY(%s) AND deleted_at IS NOT NULL "
                                    "AND dropped_at IS NULL", (now, tenant, ask["keys"])).rowcount}


# ------------------------------------------------------------------- reading

def _runs_of(conn, tenant, ask, now) -> dict:
    # `about`: the ticket the chain began with, in the start's own words; no later step can say another.
    found = {run: {"start": start, "step": step, "try": number, "name": name, "workflow": workflow, "repository": repository,
                   "about": about}
             for run, start, step, number, name, workflow, repository, about in conn.execute(
                 "SELECT run_id, start_key, step, try, name, workflow, repository, about FROM run_chain_run WHERE tenant_id = %s AND run_id = ANY(%s)", (tenant, ask["runs"]))}
    return {"runs": {run: found.get(run) for run in ask["runs"]}}


def _show(conn, tenant, ask, now) -> dict:
    """The open chains and those that ended within `hours`, the newest first. `before`: only those after this one in that order, for a reader that goes on
    where the last answer stopped."""
    chains, last = [], (None, None)
    if ask["before"]:
        last = conn.execute("SELECT created_at, start_key FROM run_chain WHERE tenant_id = %s AND start_key = %s AND (%s::text IS NULL OR home = %s)",
                            (tenant, ask["before"], ask["home"], ask["home"])).fetchone()
        if last is None:
            return _refused("unknown_start")
    for start, home, kind, name, state, why, created, over, lost, words in conn.execute(
            "SELECT start_key, home, kind, name, state, why, created_at, over_at, not_kept, words FROM run_chain WHERE tenant_id = %(t)s AND (state = 'open' OR over_at > %(since)s) "
            "AND (%(home)s::text IS NULL OR home = %(home)s) AND (%(kind)s::text IS NULL OR kind = %(kind)s) "
            "AND (%(at)s::timestamptz IS NULL OR (created_at, start_key) < (%(at)s, %(last)s)) ORDER BY created_at DESC, start_key DESC LIMIT %(most)s",
            {"t": tenant, "since": now - timedelta(hours=ask["hours"]), "home": ask["home"], "kind": ask["kind"], "at": last[0], "last": last[1],
             "most": ask["most"] + 1}).fetchall():
        steps, waits = [], []
        for step, was, number, run, reason, made, started, claimed, settled, held in conn.execute(
                "SELECT step, state, try, run_id, why, created_at, started_at, claimed_at, settled_at, held_since FROM run_chain_step WHERE tenant_id = %s AND start_key = %s "
                "ORDER BY created_at, step", (tenant, start)).fetchall():
            steps.append({"step": step, "state": was, "try": number, "run": run, "why": reason, "since": _iso(settled or claimed or started or made)})
            if was in ("ready", "started") and (since := held or (started if was == "started" else None)):
                waits.append(since)
        chains.append({"start": start, "home": home, "kind": kind, "name": name, "state": state, "why": why, "created_at": _iso(created), "over_at": _iso(over), "steps": steps, **_machine(words),
                       "not_kept": lost,          # why its work did not stay for the next round, when it asked for that
                       "waiting_since": _iso(min(waits, default=None))})          # since when a step waits for its job to begin (no free runner, or no start)
    count, size = conn.execute("SELECT count(*), coalesce(sum(bytes), 0) FROM run_chain_object WHERE tenant_id = %s AND stored_at IS NOT NULL AND deleted_at IS NULL",
                               (tenant,)).fetchone()
    # Said when there are more: a planner that takes a part for the whole starts work twice.
    return {"chains": chains[:ask["most"]], "more": len(chains) > ask["most"], "kept": {"files": count, "bytes": int(size)}}


_DOES = {"begin": _begin, "ask": _ask, "take": _take, "sent": _sent, "unsent": _unsent, "watch": _watch, "look": _look, "ended": _ended, "register": _register,
         "open": _open, "claim": _claim, "end": _end, "wait": _wait, "woke": _woke, "holder": _holder_of, "file": _file, "put": _put, "kept": _kept, "earlier": _earlier, "sweep": _sweep, "swept": _swept, "copies": _copies, "copied": _copied,
         "keeps": _keeps, "letgo": _letgo,
         "runs": _runs_of, "show": _show}
