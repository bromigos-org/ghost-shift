#!/usr/bin/env python3
"""Replay recorded runs through the rereads-after-compaction signal
(ticket 4082, control#4401; agentlib/rereadwatch.py; docs/bench.md,
"Rereads after compaction").

    python3 scripts/reread_replay.py CASES.json [--json] [--rereads 3]

Offline, no credentials. CASES.json is {"cases": [{"id": ..., "outcome":
"loop" | "completed", "stream": "<file>"}, ...]}: each case one recorded run
of a coding CLI, its messages one JSON object a line (Claude Code's
stream-json, OpenCode's `--format json`), the file named relative to
CASES.json. `loop` is a run confirmed to have looped; `completed` one that
finished its work.

Each case is replayed twice, message by message: through the new signal,
and through today's live stop rule (agentlib/progresswatch.py, with this
repository's business.yml `limits.no_progress_turns` and `_repeats`; its
`_minutes` is not replayed, a recording has no clock). The replay cannot see
the checkout, so a write call counts as the checkout moving.

The report: for each confirmed loop, the turn of the signal's first flag
against the turn the live rule stopped it. A loop the live rule never
stopped (the recording ends first) is shown with where the recording ends,
and never counted as a live stop or as flagged sooner;
the false alarms, completed runs the signal flagged; and whether the signal
can stop a live run (`live`: the modules besides this one that import it,
which must be none). Exit 0 with a report, 2 when the cases cannot be read,
1 when a live module imports the signal.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, progresswatch, rereadwatch  # noqa: E402

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
OUTCOMES = ("loop", "completed")
MODULE = "rereadwatch"


class CaseError(ValueError):
    pass


def load(path: str) -> list[dict]:
    """The cases, each with its messages; CaseError says what is wrong."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        raise CaseError(f"{path}: {error}") from None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list) or not data["cases"]:
        raise CaseError(f"{path}: not {{\"cases\": [...]}} with at least one case")
    base, out, seen = os.path.dirname(os.path.abspath(path)), [], set()
    for index, case in enumerate(data["cases"]):
        where = f"case {index + 1}"
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"]:
            raise CaseError(f"{where}: no `id`")
        if case["id"] in seen:
            raise CaseError(f"{where}: `id` {case['id']} twice")
        seen.add(case["id"])
        if case.get("outcome") not in OUTCOMES:
            raise CaseError(f"{where}: `outcome` is not one of {', '.join(OUTCOMES)}")
        stream = case.get("stream")
        if not isinstance(stream, str) or not stream or os.path.isabs(stream) or ".." in stream.replace("\\", "/").split("/"):
            raise CaseError(f"{where}: `stream` is not a file beside the cases")
        messages = []
        try:
            with open(os.path.join(base, stream), encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if line.strip():
                        messages.append(json.loads(line))
        except OSError as error:
            raise CaseError(f"{where}: {error}") from None
        except ValueError as error:
            raise CaseError(f"{where}: {stream} line {number}: {error}") from None
        out.append({"id": case["id"], "outcome": case["outcome"], "messages": messages})
    return out


def live_rule() -> dict:
    """Today's live stop rule, from business.yml as the work job reads it (work.py `no_progress`)."""
    cfg = config.load()
    return {"turns": cfg.limit("no_progress_turns"), "repeats": cfg.limit("no_progress_repeats")}


def replay(case: dict, rule: dict, rereads: int) -> dict:
    signal = rereadwatch.RereadSignal(rereads)
    moved = [False]

    def checkout_moved() -> bool:
        said, moved[0] = moved[0], False
        return said
    watch = progresswatch.ProgressWatch(minutes=0, turns=rule.get("turns") or 0, repeats=rule.get("repeats") or 0, moved=checkout_moved)
    stop_turn = None
    for message in case["messages"]:
        signal.see(message)
        if stop_turn is None:
            moved[0] = moved[0] or rereadwatch.wrote(message)
            watch.see(message)
            if watch.hit:
                stop_turn = watch.turns_seen
    # stop_turn is None when the live rule never stopped the recording: it ran to its end (`turns`).
    return {"id": case["id"], "outcome": case["outcome"], "turns": signal.turns, "compactions": signal.compactions,
            "flag_turn": signal.flag_turn, "flag_path": signal.flag_path, "stop_turn": stop_turn, "stop": watch.reason or None}


def _imports_signal(tree) -> bool:
    """Whether a parsed module imports the signal in any form: `import
    agentlib.rereadwatch`, `from agentlib import rereadwatch` (one line or
    several), `from agentlib.rereadwatch import RereadSignal`, `from
    .rereadwatch import ...`, or importlib.import_module / __import__ of a
    name that ends in it."""
    def named(name) -> bool:
        return isinstance(name, str) and (name == MODULE or name.endswith("." + MODULE))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(named(alias.name) for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (named(node.module) or any(alias.name == MODULE for alias in node.names)):
            return True
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if called in ("import_module", "__import__") and named(node.args[0].value):
                return True
    return False


def live_importers(root: str = SCRIPTS) -> list[str]:
    """The Python files under scripts/ besides this one and the signal's own
    that import it. A file that cannot be read or parsed is listed too: it
    cannot be shown not to import it."""
    own = {os.path.abspath(__file__), os.path.abspath(rereadwatch.__file__)}
    found = []
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.abspath(os.path.join(folder, name))
            if not name.endswith(".py") or path in own:
                continue
            shown = os.path.relpath(path, os.path.dirname(root))
            try:
                with open(path, encoding="utf-8") as handle:
                    tree = ast.parse(handle.read(), filename=path)
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                found.append(shown + " (cannot be read or parsed)")
                continue
            if _imports_signal(tree):
                found.append(shown)
    return sorted(found)


def report(rows: list[dict], live: list[str], rule: dict, rereads: int) -> dict:
    loops = [r for r in rows if r["outcome"] == "loop"]
    done = [r for r in rows if r["outcome"] == "completed"]
    # Only a loop the live rule really stopped is compared with it: the end of a recording is not a live stop.
    stopped = [r for r in loops if r["stop_turn"] is not None]
    sooner = [r for r in stopped if r["flag_turn"] is not None and r["flag_turn"] < r["stop_turn"]]
    return {"rule": rule, "rereads": rereads, "cases": rows,
            "loops": {"runs": len(loops), "flagged": sum(1 for r in loops if r["flag_turn"] is not None), "live_stopped": len(stopped),
                      "sooner": len(sooner), "turns_saved": sorted(r["stop_turn"] - r["flag_turn"] for r in sooner),
                      "never_stopped": len(loops) - len(stopped),
                      "never_stopped_flagged": sum(1 for r in loops if r["stop_turn"] is None and r["flag_turn"] is not None)},
            "completed": {"runs": len(done), "false_alarms": sum(1 for r in done if r["flag_turn"] is not None)},
            "live": live}


def text(found: dict) -> str:
    rule = found["rule"]
    lines = [f"Rereads after compaction ({found['rereads']} in a row with nothing new), against the live stop rule "
             f"({rule.get('turns')} turns with no progress, or {rule.get('repeats')} identical calls).", "", "Confirmed loops:"]
    for row in found["cases"]:
        if row["outcome"] != "loop":
            continue
        flag = f"first flag at turn {row['flag_turn']}" if row["flag_turn"] is not None else "never flagged"
        if row["stop_turn"] is None:
            lines.append(f"- {row['id']}: {flag}; the live rule never stopped it (the recording ends at turn {row['turns']}) "
                         f"(compactions: {row['compactions']})")
            continue
        where = f"live stop ({row['stop']}) at turn {row['stop_turn']}"
        gap = ""
        if row["flag_turn"] is not None:
            gap = f": {row['stop_turn'] - row['flag_turn']} turns sooner" if row["flag_turn"] < row["stop_turn"] else ": not sooner"
        lines.append(f"- {row['id']}: {flag}, {where}{gap} (compactions: {row['compactions']})")
    loops, done = found["loops"], found["completed"]
    lines += ["", f"Loops flagged: {loops['flagged']} of {loops['runs']}. Of the {loops['live_stopped']} the live rule stopped, "
              f"flagged sooner: {loops['sooner']}. Never stopped by the live rule: {loops['never_stopped']} "
              f"(flagged: {loops['never_stopped_flagged']}), not counted as sooner.",
              f"False alarms on completed runs: {done['false_alarms']} of {done['runs']}."]
    for row in found["cases"]:
        if row["outcome"] == "completed" and row["flag_turn"] is not None:
            lines.append(f"- {row['id']}: flagged at turn {row['flag_turn']} on {row['flag_path']}, and the run completed")
    if found["live"]:
        lines.append("Live runs: NOT replay only: " + ", ".join(found["live"]) + " imports the signal.")
    else:
        lines.append("Live runs: replay only. No live module imports the signal, and it holds no process: it cannot stop a run.")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("cases")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--rereads", type=int, default=rereadwatch.REREADS)
    args = parser.parse_args(argv)
    try:
        cases = load(args.cases)
    except CaseError as error:
        print(f"reread_replay: {error}", file=sys.stderr)
        return 2
    rule = live_rule()
    found = report([replay(case, rule, args.rereads) for case in cases], live_importers(), rule, args.rereads)
    print(json.dumps(found, indent=2) if args.json else text(found))
    return 1 if found["live"] else 0


if __name__ == "__main__":
    sys.exit(main())
