#!/usr/bin/env python3
"""Replay recorded cheap drafts of small tickets through a cross-family
judge's recorded answers (ticket 2565, control#4356; agentlib/shadowdraft.py).

    python3 scripts/shadow_draft_replay.py CASES.json [--cap 20] [--json]

CASES.json is {"cases": [...]}, each case {ticket, item: {title, body,
labels}, outcome: merged | reverted | not_merged, draft: {model, account?,
input_tokens, cached_tokens?, output_tokens, window?: {before, after}, diff},
judge: {model, account?, answer, input_tokens, output_tokens, window?}}.
The planner's lanes and the model families are this repository's
business.yml; ChatGPT's credits per million are data/routing-costs.json.
A business without that file (it is this one's own, and a copy made for
another has none) gets no ChatGPT quota: each such row's `used` is unknown,
and the command says why on stderr. A file that is there and wrong is an
error (exit 2), never read as "no prices".

It asks no model, reads no ledger and needs no credentials: it prints each
sampled ticket's judge score, tokens, quota use and real outcome, and the
table of kept drafts against outcomes. Nothing is routed or pushed.
Exit 2 when the file cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, routingcost, shadowdraft  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("cases")
    parser.add_argument("--cap", type=int, default=shadowdraft.CAP)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        with open(args.cases, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"cannot read {args.cases}: {error}", file=sys.stderr)
        return 2
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        print(f"{args.cases}: expected an object with a list `cases`", file=sys.stderr)
        return 2
    root = config.repo_root()
    cfg = config.load(os.path.join(root, "business.yml"), need_timezone=False)
    try:
        credits = routingcost.load(root).get("chatgpt_credits_per_million") or {}
    except FileNotFoundError:
        credits = {}
        print("no data/routing-costs.json in this business: ChatGPT plan quota is not priced (shown as unknown)", file=sys.stderr)
    except (OSError, ValueError) as error:
        print(f"cannot read data/routing-costs.json: {error}", file=sys.stderr)
        return 2
    try:
        result = shadowdraft.replay(data["cases"], cfg.writers_lanes, cfg.review_model_families, credits, cap=args.cap)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=1) if args.json else shadowdraft.render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
