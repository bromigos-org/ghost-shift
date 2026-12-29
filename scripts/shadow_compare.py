#!/usr/bin/env python3
"""Compare local cron/controller plans and GitHub/store ledgers without acting."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agentlib import ledgerdirect, ledgerread, ledgersource, ledgerstore
from controller import decisions
from ledger_sources import _text


def plan_keys(plan, source):
    if plan is None:
        return None
    actions = plan.get("actions") if isinstance(plan, dict) else None
    if not isinstance(actions, list) or any(
        not isinstance(action, dict) or not isinstance(action.get("type"), str) or not action["type"]
        for action in actions
    ):
        raise ValueError(f"{source} plan must have an actions array of typed objects")
    try:
        return decisions(plan)
    except AttributeError:
        raise ValueError(f"{source} plan has a malformed action") from None


def scheduling(tick, controller):
    if tick is not None:
        if not isinstance(tick, dict) or tick.get("schema") != 1 or not isinstance(tick.get("plan"), dict):
            raise ValueError("cron input must be a schema 1 cycle-plan artifact or null")
        tick = tick["plan"]
    cron = plan_keys(tick, "cron")
    shadow = plan_keys(controller, "controller")
    missing = [source for source, records in (("cron", cron), ("controller", shadow)) if records is None]
    if missing:
        return {"missing_plans": missing}
    return {
        "matches": len(cron & shadow),
        "only_cron": sorted(cron - shadow),
        "only_controller": sorted(shadow - cron),
        "missing_plans": [],
    }


def github_lines(comments):
    if not isinstance(comments, list) or any(
        not isinstance(comment, dict) or not isinstance(comment.get("user"), dict)
        or not isinstance(comment.get("body"), str) for comment in comments
    ):
        raise ValueError("GitHub ledger must contain an array of comment objects")
    by_key = {}
    for line in ledgerstore.mirror_lines(comments):
        key = ledgerdirect.direct_key(line["comment_id"])
        if key in by_key:
            raise ValueError(f"GitHub comment {line['comment_id']} is given twice")
        by_key[key] = line
    return by_key


def store_lines(part):
    if not isinstance(part, dict) or not isinstance(part.get("lines"), list):
        raise ValueError("store ledger must have a lines array")
    lines = ledgerread.whole_seconds(ledgersource.unfold(part)["lines"])
    if problem := ledgerread._bad_line(lines):
        raise ValueError(f"invalid store ledger: {problem}")
    if part.get("left"):
        return None
    return {line["key"]: line for line in lines if line["key"].startswith("st-")}


def ledgers(github, store):
    if not isinstance(github, dict):
        raise ValueError("GitHub input must be an object mapping ledger names to comments")
    if not isinstance(store, dict) or store.get("schema") != 2 or not isinstance(store.get("ledgers"), dict):
        raise ValueError("store input must be a schema 2 ledgers file")
    parts = store["ledgers"]
    report = {}
    for name in sorted(github.keys() | parts.keys()):
        legacy = github_lines(github[name]) if name in github else None
        shadow = store_lines(parts[name]) if name in parts else None
        missing = [source for source, records in (("github", legacy), ("store", shadow)) if records is None]
        if missing:
            report[name] = {"missing_sources": missing}
            continue
        paired = legacy.keys() & shadow.keys()
        different = sorted(legacy[key]["comment_id"] for key in paired if _text(legacy[key]) != _text(shadow[key]))
        report[name] = {
            "matches": len(paired) - len(different),
            "different_text": different,
            "missing_in_store": sorted(legacy[key]["comment_id"] for key in legacy.keys() - shadow.keys()),
            "missing_in_github": sorted(shadow.keys() - legacy.keys()),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cron", type=Path, help="cycle-plan.json from an old cron run")
    parser.add_argument("controller", type=Path, help="plan.json from the corresponding shadow pass")
    parser.add_argument("github", type=Path, help="GitHub issue comments grouped by ledger name")
    parser.add_argument("store", type=Path, help="ledgers.json from the store fetch")
    args = parser.parse_args()
    try:
        cron, controller, github, store = (
            json.loads(path.read_text(encoding="utf-8"))
            for path in (args.cron, args.controller, args.github, args.store)
        )
        result = {"scheduling": scheduling(cron, controller), "ledgers": ledgers(github, store)}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
