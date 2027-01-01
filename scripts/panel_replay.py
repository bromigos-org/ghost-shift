#!/usr/bin/env python3
"""One frozen reviewer against a panel's majority, on the replay suite's
labeled cases (ticket 2459, the rest of control#2758 / ticket 1887;
agentlib/panelscore.py).

    python3 scripts/panel_replay.py score --answers FILE [--json]

Offline, no credentials: scores an answers file (below) and prints both
accuracy scores on the same cases: the single reviewer's verdict and the
panel's majority, each against the case's known outcome
(agentlib/replaycases.py `expected`). Exit 2 when the file cannot be scored,
1 when no case has a verdict from both sides (no comparison).

    CONTROL_TOKEN=... GH_TOKEN=... REVIEW_GATEWAY_KEY=... \\
        python3 scripts/panel_replay.py ask --single MODEL --panel M1,M2,M3 --out FILE [--limit 20] [--days 30]

The authorized historical replay, by hand: reads the cases from the Runs
and Reviews ledgers (scripts/replay.py `read_cases`), shows each model the
change as a review would (`materials`, review.py `build_prompt`), asks each
pinned model once per case through the gateway with today's rubric and no
fallback model (review.py `ask_gate` with that one model), writes every
answer, the scores and the sha256 of the rubric it sent to FILE, and prints the
scorecard. FILE is written only when the result can be scored and at least
one case has a verdict from both sides (exit 2 and exit 1 otherwise, and an
existing FILE is left as it was). It never records a review, posts
anything, or changes the live gate.

Diagnostics (`::error::` lines) go to stderr, so stdout contains only the scorecard.
With --json, a scorecard is one JSON object.

The answers file: {"schema": 1, "single": MODEL, "panel": [MODEL, ...],
"prompt_sha256": ..., "cases": [replay cases], "answers": {case id:
{model: approve | request_changes | unavailable}}, "scores": scorecard data}.
Offline scoring recomputes the scores from the labeled cases and answers.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import panelscore  # noqa: E402

MAX_CASES = 50
MAX_DAYS = 62


def ask_model(cfg, case: dict, found: dict, model: str, key: str) -> str:
    """One pinned model's verdict on one case, as the gate would be asked
    (the same prompt, the same parser), with no fallback model:
    approve, request_changes or unavailable."""
    import review as reviewing
    from agentlib import verdict

    text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['issue']}", "", "", found["title"], found["body"],
                                  found["diff"], [], changed=found["changed"])
    status, note, answer = reviewing.ask_gate(cfg, reviewing.final_prompt(text), key, (model,))
    status, answer, error = reviewing.checked_answer(status, answer)
    if status != "ok" or error:
        return "unavailable"
    result = verdict.evaluate(answer, status, note, changed=found["changed"])
    return result["verdict"] if result["verdict"] in panelscore.VERDICTS else "unavailable"


def replay(cfg, gh, cases: list[dict], single: str, panel: list[str], key: str, ask=ask_model) -> dict:
    """The answers file for `cases`: each model asked once per case (a
    model both single and on the panel is asked once). A case GitHub cannot
    give is kept with every answer `unavailable`, so the scorecard lists it.
    The rubric (prompts/review.md) is read once, here: that one text is put
    in every request (review.py `build_prompt` reads it through
    `prompts.load_template`, which answers with it while the replay asks, as
    replay.py `ask_gate` pins a candidate) and its sha256 is `prompt_sha256`,
    so the digest is always of the rubric that was sent."""
    import replay as replaying
    from agentlib import prompts

    rubric = prompts.load_template("review.md")
    real = prompts.load_template
    prompts.load_template = lambda name: rubric if name == "review.md" else real(name)
    try:
        models = list(dict.fromkeys([single, *panel]))
        answers = {}
        for case in cases:
            found = replaying.materials(gh, cfg.org, case)
            answers[case["id"]] = {m: ("unavailable" if found is None else ask(cfg, case, found, m, key)) for m in models}
    finally:
        prompts.load_template = real
    return {"schema": panelscore.SCHEMA, "single": single, "panel": list(panel), "prompt_sha256": hashlib.sha256(rubric.encode("utf-8")).hexdigest(),
            "cases": cases, "answers": answers}


def show(data: dict, as_json: bool, *, output_path: str | None = None) -> int:
    """Print the scorecard, saving a comparable result first if requested.

    Return 0 for success, 1 for no comparison, or 2 for invalid data or a write error.
    """
    problems = panelscore.check(data)
    scored = None
    code = 0
    if problems:
        print("::error::the answers file cannot be scored: " + "; ".join(problems[:10]), file=sys.stderr)
        code = 2
    else:
        scored = panelscore.score(data)
        if not scored["cases"]:
            print("::error::no comparison: no case has a verdict from both the single reviewer and the panel's majority", file=sys.stderr)
            code = 1
    if output_path is not None:
        if code:
            print(f"::error::{output_path} was not written; a file already there is left as it was", file=sys.stderr)
        else:
            try:
                write_answers(output_path, {**data, "scores": scored})
            except OSError as error:
                print(f"::error::cannot write the answers file {output_path}: {error}", file=sys.stderr)
                return 2
    if scored is None:
        return code
    if as_json:
        print(json.dumps({"schema": panelscore.SCHEMA, **scored}, indent=1, sort_keys=True))
    else:
        print(panelscore.scorecard(data, scored))
    return code


def write_answers(path: str, data: dict) -> None:
    """`data` to `path` whole or not at all: a new temporary file of our own
    beside it (created exclusively, so no file or link already there is
    opened), then renamed over `path`. Only that temporary file is removed
    if anything fails."""
    folder, name = os.path.split(os.path.abspath(path))
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=1)
            out.write("\n")
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(temporary)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="panel_replay.py")
    sub = parser.add_subparsers(dest="command", required=True)
    scoring = sub.add_parser("score", help="score an answers file, offline")
    scoring.add_argument("--answers", required=True)
    scoring.add_argument("--json", action="store_true")
    asking = sub.add_parser("ask", help="the live replay: ask each pinned model on each case and write the answers file")
    asking.add_argument("--single", required=True, help="the frozen single reviewer's gateway model")
    asking.add_argument("--panel", required=True, help="the panel's gateway models, comma separated")
    asking.add_argument("--out", required=True)
    asking.add_argument("--limit", type=int, default=20)
    asking.add_argument("--days", type=int, default=30)
    asking.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "score":
        try:
            with open(args.answers, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as error:
            print(f"::error::cannot read the answers file {args.answers}: {error}", file=sys.stderr)
            return 2
        return show(data, args.json)
    panel = [m.strip() for m in args.panel.split(",") if m.strip()]
    if len(panel) < 2 or len(set(panel)) != len(panel):
        print("::error::--panel must name at least two distinct models", file=sys.stderr)
        return 2
    key = os.environ.get("REVIEW_GATEWAY_KEY", "")
    if not key:
        print("::error::REVIEW_GATEWAY_KEY is not set: the live replay asks the gateway, and nothing was asked", file=sys.stderr)
        return 2
    import replay as replaying
    from agentlib import config, runtime

    cfg = config.load()
    cases = replaying.read_cases(cfg, runtime.github_from_env("CONTROL_TOKEN"), runtime.now(), max(1, min(args.days, MAX_DAYS)))
    cases = cases[:max(1, min(args.limit, MAX_CASES))]
    data = replay(cfg, runtime.github_from_env("GH_TOKEN"), cases, args.single, panel, key)
    return show(data, args.json, output_path=args.out)


if __name__ == "__main__":
    sys.exit(main())
