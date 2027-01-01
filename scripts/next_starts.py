#!/usr/bin/env python3
"""The last plan's next ready starts, for the slots that freed since
(docs/how-it-works.md, "A slot that frees between two plans").

    CONTROL_TOKEN=... python3 scripts/next_starts.py "$RUNNER_TEMP"      # tick.yml, before Plan

A plan works out a few ready starts more than there are free slots
(`next_starts`, agentlib/planner.py). This step takes them from the newest
tick that kept its plan (its artifact `cycle-plan`, scripts/cycle_plan.py),
leaves them in DIR/next.json in a plan's own form, and names their
repositories in the step output `repos`. The Act step after it
(scripts/act.py `start_next`) asks everything a start depends on again, and
starts one for each slot that is free now. It runs in a tick that yields to
the pace too: the end of a ghost's run wakes such a tick.

Taken only from a tick.yml run that checks out, its artifact held to
GitHub's digest, no older than MAX_AGE. Left out: a ticket that plan's own
actions touch, one the Lead or a person has asked something about since
(lead.json and choices.json, which the steps before left; without them
nothing is taken, for a pause may be in them), and one whose Claude account
the broker holds at its limit. Everything left out waits for this tick's Plan.
Nothing is taken from a plan made with other settings than this checkout's
(config.py `settings_digest`): a paused project, a repository left out or
moved, a lower limit is a line there, and no ticket shows it.
And nothing at all unless this is the tick that counts (scripts/tick_turn.py,
asked here as before Act, before a token that writes is minted).

On the lab's forge (AGENT_RUN_PLACE is `forge`) no artifact can be read back:
there the last plan's part comes from the file each tick hands the session
store (session_tick.py `next_of`; docs/sessions.md, "What the forge's tick
hands over"), held to the store's digest, and every rule above holds. No
CONTROL_TOKEN there.

Never a failed tick. Standard library only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import zipfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, choices, config, markers, prompts, runtime, starts  # noqa: E402
import cycle_plan  # noqa: E402
import plan_kept  # noqa: E402
import tick_turn  # noqa: E402

FILE = "cycle-plan.json"
# Older than this, too much that no ticket shows may have changed (a plan every 18 minutes at the median, 23 at the 90th percentile).
MAX_AGE = timedelta(minutes=45)
# On the lab's forge: how many of the files handed over within MAX_AGE are opened, at most (11 ticks in 45 minutes was the most seen).
MOST_HANDED = 24
OUT = "next.json"


class Nothing(Exception):
    """Why nothing is taken: one sentence for the log."""


def last_plan_here(now) -> dict:
    """`last_plan` on the lab's forge: what the newest tick before this one left for the next, from the session store."""
    import session_tick     # here, not above: a tick at GitHub needs none of it
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not session_tick.brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise Nothing("AGENT_BROKER_URL is not an address like http://host:port")
    try:
        found = session_tick.last_next(broker, runtime.run_id(), now - MAX_AGE, MOST_HANDED)
    except session_tick.NotSent as error:
        raise Nothing(f"the last plan could not be had from the session store ({error})") from None
    if found is None:
        raise Nothing("no recent tick kept a plan")
    run, plan = found
    return in_time(plan, now, f"tick {run}'s plan could not be read")


def in_time(plan: dict, now, broken: str) -> dict:
    try:
        began = markers.parse_time(plan["generated_at"])
    except (KeyError, TypeError, ValueError):
        raise Nothing(broken) from None
    if not timedelta(0) <= now - began <= MAX_AGE:
        raise Nothing(f"the last plan is from {plan['generated_at']}, more than {MAX_AGE.seconds // 60} minutes ago")
    return plan


def keepers(gh, cfg) -> set:
    """The runs GitHub lists an artifact of the plan's name for, the newest 100: one call, however many ticks kept none.
    It only says where to look: any workflow's run can upload one under that name."""
    page = gh.get(f"repos/{cfg.org}/{cfg.control_repo}/actions/artifacts", name=cycle_plan.ARTIFACT, per_page=100)
    return {(a.get("workflow_run") or {}).get("id") for a in (page or {}).get("artifacts") or [] if isinstance(a, dict) and not a.get("expired")}


def last_plan(gh, cfg, now) -> dict:
    """The newest kept plan, checked. Ticks that yielded, or ran out of allowance or time, kept none and are passed over,
    however many: until 2026-12-25 only the 8 newest ticks were looked at, and in 34 hours that hid a plan no older than
    MAX_AGE 11 times, each time after 8 or more short ticks."""
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
    ticks = plan_kept.candidates(gh, cfg, branch, runtime.run_id(), now)
    kept_one = keepers(gh, cfg) if ticks else set()
    for run in (tick for tick in ticks if tick["id"] in kept_one):
        artifact = gh.run_artifact(cfg.org, cfg.control_repo, run["id"], cycle_plan.ARTIFACT)
        if artifact is None:
            continue
        raw = gh.artifact_zip(cfg.org, cfg.control_repo, artifact["id"], cycle_plan.MAX_PLAN_BYTES)
        if str(artifact.get("digest") or "") != f"sha256:{hashlib.sha256(raw).hexdigest()}":
            raise Nothing(f"tick {run['id']}'s plan does not match the digest GitHub has for it")
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if archive.namelist() != [FILE] or archive.getinfo(FILE).file_size > cycle_plan.MAX_PLAN_BYTES:
                    raise Nothing(f"tick {run['id']}'s plan is not the one file it should be")
                kept = json.loads(archive.read(FILE).decode("utf-8"))
            plan = kept["plan"]
        except (zipfile.BadZipFile, KeyError, TypeError, ValueError, RecursionError):
            raise Nothing(f"tick {run['id']}'s plan could not be read") from None
        if kept.get("schema") != cycle_plan.SCHEMA or kept.get("run_id") != str(run["id"]):
            raise Nothing(f"tick {run['id']}'s plan names another run")
        return in_time(plan, now, f"tick {run['id']}'s plan could not be read")
    raise Nothing("no recent tick kept a plan")


# The most changed parts the round's line names.
MOST_NAMED = 6


def same_settings(plan: dict) -> dict:
    """The plan, when it was made with the settings of this checkout, as they parse (config.start_settings): a
    comment, the layout or a part no start depends on (config.START_FREE) changes nothing; any other part, a new key
    too, holds the starts back, and the line names it. A file that does not parse holds them back too. A plan from
    before the parts are kept: the three files' bytes decide, as before. A new commit of the engine alone changes none.
    2026-12-24: the three files changed 17 times in a day (a ledger's place, comments, the review gate's budget), and
    each held every start back until the next full Plan: in 6 of 13 rounds looked at, none was taken."""
    made_with, parts = plan.get("settings"), plan.get("settings_parts")
    if not made_with:
        raise Nothing("the last plan does not say which settings it was made with")
    if not isinstance(parts, dict):
        if made_with != config.settings_digest():
            raise Nothing(f"{', '.join(config.SETTINGS[:-1])} or {config.SETTINGS[-1]} changed since the last plan")
        return plan
    try:
        now = config.start_settings()
    except config.SettingsUnread as error:
        raise Nothing(f"{error}: nothing of the last plan is used") from None
    changed = sorted(part for part in set(parts) | set(now) if parts.get(part) != now.get(part))
    if changed:
        named = ", ".join(changed[:MOST_NAMED]) + (f" and {len(changed) - MOST_NAMED} more" if len(changed) > MOST_NAMED else "")
        raise Nothing(f"what a start depends on changed since the last plan: {named}")
    return plan


def said_since(directory: str) -> tuple[str, set]:
    """(all the Lead and people asked for since, as text; the Claude accounts held at their limit)."""
    found = []
    for name in ("lead.json", "choices.json"):
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                found.append(json.load(handle))
        except (OSError, ValueError, RecursionError):
            raise Nothing(f"what people and the Lead asked for since is not known ({name})") from None
    lead, asked = found
    if not isinstance(lead, dict) or not isinstance(asked, dict):
        raise Nothing("what people and the Lead asked for since could not be read")
    held = {hold.get("account") for hold in lead.get("holds") or [] if isinstance(hold, dict)}
    return json.dumps([lead.get("requests") or [], asked.get("choices") or []]), held


def named(text: str, repo: str, issue: int) -> bool:
    """Is this ticket in what was asked, as `repo#7`, by its address or as the two fields of a request? Any mention counts."""
    number = rf"{int(issue)}(?![0-9])"
    return bool(re.search(rf"(?<![\w.-]){re.escape(repo)}(?:#|/issues/){number}", text, re.I)
                or (re.search(rf'"{re.escape(repo)}"', text, re.I) and re.search(rf'"(?:issue|number)": "?{number}', text)))


def take(plan: dict, text: str, held: set, now) -> dict:
    """A plan with no action of its own: the last one's next starts that nothing since stands against."""
    touched = {(a.get("repo"), a.get("issue") or a.get("number")) for a in plan.get("actions") or [] if isinstance(a, dict)}
    found = [a for a in plan.get("next_starts") or [] if isinstance(a, dict) and isinstance(a.get("repo"), str) and type(a.get("issue")) is int
             and (a["repo"], a["issue"]) not in touched and not named(text, a["repo"], a["issue"])
             and not (a.get("family") in ("claude", "", None) and a.get("account") in held)]
    # Reviews that waited only for a place on the lab's model (planner `next_reviews`): Act asks again whether a place is
    # free, the pull request still open at that head, and no review of it started since the plan (`start_next_reviews`).
    reviews = [a for a in plan.get("next_reviews") or [] if isinstance(a, dict) and a.get("type") == "review" and isinstance(a.get("repo"), str)
               and type(a.get("pr")) is int and isinstance(a.get("sha"), str) and re.fullmatch(r"[0-9a-f]{40}", a["sha"]) and a.get("account") == 0
               and (a["repo"], a["pr"]) not in touched and not named(text, a["repo"], a["pr"])]
    if not found and not reviews:
        raise Nothing("the last plan left no start for a slot that frees")
    active, cost = plan.get("active_runs") or {}, plan.get("cost") or {}
    # The round this tick begins is one more to keep GitHub's allowance for; the last one is spent.
    rounds = [*(active.get("rounds") or []), {"at": plan["generated_at"], "seconds": cost.get("seconds"), "calls": cost.get("calls")}]
    return {"generated_at": markers.iso(now), "planned_at": plan["generated_at"], "actions": [], "next_starts": found,
            **({"next_reviews": reviews} if reviews else {}), "active_runs": {"moved": active.get("moved") or [], "rounds": rounds}}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: next_starts.py DIR", file=sys.stderr)
        return 2
    try:
        cfg = config.load()
        runtime.require_control_repo(cfg)
        text, held = said_since(argv[0])
        now = runtime.now()
        last = last_plan_here(now) if brokerclient.on_forge() else last_plan(runtime.github_from_env("CONTROL_TOKEN"), cfg, now)
        plan = take(same_settings(last), text, held, now)
        yes, words = tick_turn.turn(cfg)
        if not yes:
            raise Nothing(f"this tick may not act ({words})")
        with open(os.path.join(argv[0], OUT), "w", encoding="utf-8") as handle:
            json.dump(plan, handle, separators=(",", ":"))
        runtime.set_output("repos", ",".join(sorted({a["repo"] for a in [*plan["next_starts"], *plan.get("next_reviews", [])]})))
        print(f"{len(plan['next_starts'])} ready start(s) and {len(plan.get('next_reviews', []))} review(s) of the last plan, for the places that freed since.")
    except Nothing as why:
        print(prompts.one_line(f"No start before this tick's Plan: {why}.", 300))
    except runtime.Stop:
        print("::warning::no start before this tick's Plan: the step could not run (see above)")
    except Exception as error:  # noqa: BLE001 - never a failed tick
        print(f"::warning::no start before this tick's Plan: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
