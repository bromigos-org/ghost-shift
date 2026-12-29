#!/usr/bin/env python3
"""What was asked of the lead as a ticket, filed before this tick's Plan
(docs/lead.md, "Tickets").

    CONTROL_TOKEN=... AGENT_BROKER_URL=... python3 scripts/asks_first.py "$RUNNER_TEMP"      # tick.yml, before Plan

An ask needs no plan: policy.yml decides it from the ask itself and the
Tracker ledger. Until 2026-12-23 it was filed after Act all the same, so it
waited for a whole tick: 21 minutes at the median, and an hour
when the ticks between yielded to the pace. This step runs in every tick, one
that then runs no Plan too. It takes the asks from DIR/lead.json, decides them
by the planner's own code (`planner.asks_first`), and goes the way every item
goes: Act writes the ledger's line, `tickets_tick.py create` has the broker
make the item, `lead_tick.py report` answers the lead. Then the asks are taken
out of DIR/lead.json, so this tick's Plan doesn't decide them again.

Nothing else is decided here. A start, a proposal's answer and every other
request wait for Plan, as does an ask whose day is full (Plan says so on the
Status issue) or whose line is in the ledger already.

GitHub: none of the App's allowance, and no call at all when nobody asked. An
ask costs a few calls of the workflow's own token, for its ledger line.

Filed once, wherever it stops: the line comes before the item, and the broker
makes an item once by its key. Stopped before the line, this tick's Plan files
the ask; after it, the next tick's Plan finds the line and answers.

Nothing at all unless this is the tick that counts (scripts/tick_turn.py).
Never a failed tick, and never a late one: what isn't done in DEADLINE_SECONDS
(the lab or GitHub is away) Plan does. Standard library only.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, forgewrite, homes, ledgerread, planner, policy as policies, prompts, runtime, trackeritems, trackers  # noqa: E402
import act  # noqa: E402
import lead_tick  # noqa: E402
import plan as plan_step  # noqa: E402
import tick_turn  # noqa: E402
import tickets_tick  # noqa: E402

FOLDER = "asks"
DEADLINE_SECONDS, AGAIN_SECONDS = 90, 5


class OutOfTime(Exception):
    """The step's time is up."""


def out_of_time(*_a) -> None:
    raise OutOfTime(f"{DEADLINE_SECONDS} seconds are up")


def clock(seconds: int) -> None:
    """The alarm, or none (0). It rings again until it is stopped: the steps called here take any failure for their own."""
    signal.setitimer(signal.ITIMER_REAL, seconds, AGAIN_SECONDS if seconds else 0)


def asked(lead: dict | None) -> list:
    """The asks for a ticket among the lead's requests."""
    return [r for r in (lead or {}).get("requests") or [] if isinstance(r, dict) and r.get("kind") == policies.TICKET_KIND]


def decide(cfg, gh, directory: str, lead: dict) -> dict:
    """The small plan: each ask by policy.yml, with the Tracker ledger as the store and GitHub have it."""
    now = runtime.now()
    comments, _info = ledgerread.comments(gh, cfg, trackeritems.TITLE, now, plan_step.ledgers_inputs(os.path.join(directory, "ledgers.json")),
                                          months=trackeritems.MONTHS)
    tickets = {source.kind: plan_step.tracker_inputs(cfg, source.kind, os.path.join(directory, f"{source.kind}.json")) for source in trackers.SOURCES}
    return planner.asks_first(cfg, gh, now, lead, tickets, comments)


def file(directory: str, made: dict) -> set:
    """Act, the item, the answer, in a folder of their own. The asks that are done: their line is written, or the lead has its answer."""
    folder = os.path.join(directory, FOLDER)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    plan_path, results = os.path.join(folder, "plan.json"), os.path.join(folder, "lead-results.json")
    with open(plan_path, "w", encoding="utf-8") as handle:
        json.dump(made, handle)
    done = set()
    try:
        if made["actions"]:
            act.main([plan_path, "--lead-results", results, "--tracker-create", os.path.join(folder, "tracker-create.json"),
                      "--ledgers", os.path.join(directory, "ledgers.json")])
            # Its line is written: whatever comes after, the next tick finds it there and answers.
            done = {r["request_id"] for r in lead_tick._read(results).get("results") or []}
            tickets_tick.main(["create", plan_path, folder])
        print(lead_tick.report(plan_path, results))
        done |= {r["request_id"] for r in made["lead_results"]}
    finally:
        clock(0)
        shutil.rmtree(folder, ignore_errors=True)
        leave_out(os.path.join(directory, "lead.json"), done)
    return done


def leave_out(path: str, done: set) -> None:
    """The lead's file without the asks that are done, for this tick's Plan."""
    if not done:
        return
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    document["requests"] = [r for r in document["requests"] if not (isinstance(r, dict) and r.get("request_id") in done)]
    with open(path + ".new", "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    os.replace(path + ".new", path)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: asks_first.py DIR", file=sys.stderr)
        return 2
    signal.signal(signal.SIGALRM, out_of_time)
    clock(DEADLINE_SECONDS)
    try:
        runtime.require_enabled()
        cfg = config.load()
        runtime.require_control_repo(cfg)
        lead = plan_step.lead_inputs(cfg, os.path.join(argv[0], "lead.json"))
        asks = asked(lead)
        if not asks or lead["policy"] is None:
            print("Nobody asked for a ticket since the last tick." if not asks else "policy.yml could not be read: the asks wait for Plan.")
            return 0
        yes, words = tick_turn.turn(cfg)
        if not yes:
            print(f"The {len(asks)} ask(s) for a ticket wait: {prompts.one_line(words, 300)}")
            return 0
        # The control repository where it lives, as Act has it (agentlib/homes.py): on the lab's forge there is no token of GitHub's.
        gh = homes.by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg, act.this_job, writer=lambda broker: forgewrite.ForgeWrite(broker, act.this_job))
        made = decide(cfg, gh, argv[0], lead)
        done = file(argv[0], made) if made["actions"] or made["lead_results"] else set()
        print(f"Of {len(asks)} ask(s) for a ticket, {len(done)} done before this tick's Plan" + ("." if len(done) == len(asks) else "; Plan decides the rest."))
    except runtime.Stop:
        print("::warning::no ask was filed before this tick's Plan: the step could not run (see above); Plan files them")
    except Exception as error:  # noqa: BLE001 - never a failed tick: Plan files them
        print(f"::warning::the asks were not all filed before this tick's Plan: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}; Plan does the rest")
    finally:
        clock(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
