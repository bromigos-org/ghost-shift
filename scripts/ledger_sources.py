#!/usr/bin/env python3
"""The tick's step "Move the ledgers the configuration names" (docs/sessions.md,
"The store as the ledgers' record"):

    python3 scripts/ledger_sources.py move [ledgers.json]

`ledger_sources` in business.yml says where each ledger it names is to be
written: `github`, `dual` or `store`. This asks the store where each is
written now and opens the next interval towards that, one step a tick:

  * to `github`: at once;
  * to `dual`: from `github` at once; from `store` through `github`;
  * to `store`: from `github` through `dual`, which the store keeps for a
    whole day by its own clock (sessions.py LEDGER_DUAL_SECONDS). That is
    longer than any run lives, so a run that learned of `github` before the
    move is over, and none writes a comment after it that no reader takes.
    And only when its lines are there (`compared`, from the tick's file): the
    store asks for the day alone.

A ledger found moved (in the ledgers' file the tick fetched, or asked of the
store when that file never holds it) that the
configuration no longer names goes back to `github`, with a warning: its
writers write comments without asking anybody.

Only the tick may open an interval (the broker's /v1/sessions/ledger/source).
It proves itself with an identity token GitHub signs for this job, and holds
no GitHub token. It never fails the tick: whatever goes wrong is a warning,
the ledger stays where it is, and the next tick tries again.

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, ledgerdirect, ledgerread, ledgersource, ledgerstore, markers, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

GITHUB, DUAL, STORE = ledgersource.GITHUB, ledgersource.DUAL, ledgersource.STORE
ASK_ROUTE, SOURCE_ROUTE = "/v1/sessions/ledger", "/v1/sessions/ledger/source"


# A comment the store has no direct line for holds the move only when it is this young. It is not lost: what is held against
# the direct lines here is the store's own copy of it, which every reader takes for the line. It says that its writer could not
# reach the store, which in `store` would have lost it: so not while that still happens. All the time since the ledger went
# to `dual` is compared, and older ones are said in each tick's log. They don't hold it: the runs from before `dual` wrote a
# comment and nothing else, and one line missed while the store restarted would keep the ledger here for good. A line of
# another text holds it whenever it was written.
MISSED_HOURS = 12


class NoAnswer(Exception):
    pass


def parts_of(path: str) -> dict:
    """{ledger: its part} of the tick's file; {} without one."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
            parts = data.get("ledgers")
    except (OSError, ValueError, AttributeError):
        return {}
    parts = {name: ledgersource.unfold(part) for name, part in parts.items() if isinstance(part, dict)} if isinstance(parts, dict) else {}
    return ledgersource.with_more(parts, (data.get("more") or {}).get("ledgers"))


def compared(part: dict | None, ledger: str, now) -> tuple[str, bool]:
    """How a ledger's two copies compare since it went to `dual`, in words, and whether that holds it there. By the copies
    the store holds of the bot's comments, up to its last complete one, which must be of the last hours.

    On the lab's forge no newer copy is ever made, and none of its runs writes a comment (ledgerwrite.py): there the last copy
    is compared, however old, if it holds every comment there will be (`ledgerread.settled`), and a comment with no line of
    its own holds nothing: its writer was GitHub's. So the Reviews ledger, which may be the store's alone only there, gets
    there with nothing asked of GitHub."""
    if ledger in ledgerstore.NOT_FETCHED:
        return "its copies are not compared: no tick's file holds its lines, and nothing decides on them", False
    spans = ledgersource.intervals(part, ledger) if isinstance(part, dict) else None
    complete = part.get("complete") if isinstance(part, dict) else None
    copied = complete.get("at") if isinstance(complete, dict) else None
    there = brokerclient.on_forge()
    if (spans is None or ledgersource.current(spans) != DUAL or not ledgerstore.is_stamp(copied) or not isinstance(part.get("lines"), list)
            or (not ledgerread.settled(spans, markers.parse_time(copied), part["lines"]) if there else
                copied < markers.iso(now - timedelta(hours=MISSED_HOURS // 2)))):
        return "there is no copy of it from the last hours to compare", True
    lines = [line for line in ledgerread.whole_seconds(part["lines"]) if isinstance(line, dict)]
    kept = {str(line.get("key")): _text(line) for line in lines if str(line.get("key") or "").startswith("st-")}
    ours = [line for line in lines if str(line.get("key") or "").startswith("gh-") and line.get("author") == ACTIONS_BOT and type(line.get("comment_id")) is int
            and str(line.get("at") or "") >= spans[-1]["from"]]
    twins = [(line, kept.get(ledgerdirect.direct_key(line["comment_id"]))) for line in ours]
    young = markers.iso(now - timedelta(hours=MISSED_HOURS))
    missed = [line for line, twin in twins if twin is None]
    fresh = [line for line in missed if line["at"] >= young]
    other = [line for line, twin in twins if twin is not None and twin != _text(line)]
    words = [f"{len(ours)} of its comments compared, all alike" if not (missed or other) else f"{len(ours)} of its comments compared"]
    words += [f"{len(found)} {what} (comment {', '.join(str(line['comment_id']) for line in found[:5])})" for found, what in (
        (other, "with another text in the store"), (fresh, f"of the last {MISSED_HOURS} hours with no line of their own there"),
        ([line for line in missed if line["at"] < young], "older with no line of their own there")) if found]
    return ", ".join(words), bool(other or (fresh and not there))


def _text(line: dict) -> str:
    return "\n".join(row.rstrip() for row in str(line.get("body") or "").strip().splitlines())


def step(wanted: str, current: str) -> str | None:
    """The source to open next; None when it is where it should be."""
    if current == wanted:
        return None
    if wanted == DUAL and current == STORE:
        return GITHUB
    return DUAL if wanted == STORE and current == GITHUB else wanted


def moved(parts: dict) -> dict:
    """{ledger: its source} of the ledgers the tick's file shows anywhere but on `github`."""
    out = {}
    for name, part in parts.items():
        spans = ledgersource.intervals(part, name)
        if spans and ledgersource.current(spans) != GITHUB:
            out[name] = ledgersource.current(spans)
    return out


def unlisted(broker: str, wanted: dict) -> dict:
    """`moved` for the ledgers the tick's file never holds (`ledgerstore.NOT_FETCHED`), asked of the store. Quiet when it
    does not say: a ledger nobody named has nowhere to be but `github`, save by a name taken away too soon."""
    out = {}
    for ledger in ledgerstore.NOT_FETCHED:
        if ledger in ledgerstore.MOVABLE and ledger not in wanted:
            try:
                where = ask(broker, ASK_ROUTE, {"schema": 1, "ledger": ledger, "lines": [], "interval": None}).get("interval") or {}
            except NoAnswer:
                continue
            if where.get("source") in (DUAL, STORE):
                out[ledger] = where["source"]
    return out


def ask(broker: str, route: str, body: dict) -> dict:
    try:
        status, answer = brokerclient.post(broker, route, lambda: brokerclient.identity_token(broker), body, wait_for=30)
    except brokerclient.NoToken as error:
        raise NoAnswer(str(error)) from None
    if status != 200 or not isinstance(answer, dict):
        raise NoAnswer(f"the account broker answered {status}")
    return answer


def move(broker: str, ledger: str, wanted: str, asker=ask, compare=lambda: ("", False), now=None) -> str:
    """One ledger, one step: what happened, in words. `compare`: how its two copies compare, and whether that holds it in
    both places (`compared`): said each tick while it is there, so that it is known before the move."""
    where = asker(broker, ASK_ROUTE, {"schema": 1, "ledger": ledger, "lines": [], "interval": None}).get("interval")
    current, since = (where.get("source"), where.get("from")) if isinstance(where, dict) else (None, None)
    if current not in ledgersource.SOURCES:
        raise NoAnswer("the store did not say where it is written: it is older than this workflow")
    target = step(wanted, current)
    words, holds = compare() if current == DUAL else ("", False)
    words = f"; {words}" if words else ""
    if target is None:
        return current + words
    if target == STORE and holds:
        if now is not None and isinstance(since, str) and since < markers.iso(now - timedelta(days=1)):
            raise NoAnswer(f"it stays in both places{words}")
        return f"{current} since {since}, not {target} yet{words}"
    result = asker(broker, SOURCE_ROUTE, {"schema": 1, "ledger": ledger, "source": target}).get("result")
    if result == "too_soon":
        return f"{current} since {since}, {target} once that has lasted long enough{words}"
    if result not in ("opened", "same"):
        raise NoAnswer(f"the store did not open `{target}`: {str(result)[:20]}")     # too_many: a person looks
    return f"{current} -> {target}" + (f" (on the way to {wanted})" if target != wanted else "") + words


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "move" or len(argv) > 2:
        print("usage: ledger_sources.py move [ledgers.json]", file=sys.stderr)
        return 2
    try:
        cfg = config.load()
        wanted = dict(cfg.ledger_sources)
        broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
        if cfg.accounts_source != "broker" or not brokerclient.BROKER_URL_RE.fullmatch(broker):
            print("Where the ledgers are written: nothing to move (no broker).")
            return 0
        parts = parts_of(argv[1]) if len(argv) == 2 else {}
        for ledger, source in {**moved(parts), **unlisted(broker, wanted)}.items():
            if ledger not in wanted:
                print(f"::warning::The {ledger} ledger is written to `{source}` and `ledger_sources` no longer names it: back to github. "
                      "Name it `github` until it is there.")
                wanted[ledger] = GITHUB
        if not wanted:
            print("Where the ledgers are written: nothing to move.")
            return 0
    except Exception as error:  # noqa: BLE001 - never fails the tick
        print(f"::warning::Where the ledgers are written: not looked at ({type(error).__name__}: {str(error)[:200]})")
        return 0
    now = runtime.now()
    for ledger, source in sorted(wanted.items()):
        try:
            print(f"The {ledger} ledger: {move(broker, ledger, source, compare=lambda: compared(parts.get(ledger), ledger, now), now=now)}.")
        except Exception as error:  # noqa: BLE001 - the ledger stays where it is; the next tick tries again
            print(f"::warning::The {ledger} ledger was not moved towards {source} ({type(error).__name__}: {str(error)[:200]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
