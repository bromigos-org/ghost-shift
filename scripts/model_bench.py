#!/usr/bin/env python3
"""Models side by side in the gate's chair, on a fixed set of our own changes.

    GH_TOKEN=... REVIEW_GATEWAY_KEY=... python3 scripts/model_bench.py \
        --models gpt-6.3-astra,gpt-6.2-sol --out /tmp/bench.jsonl [--gateway https://...] [--set clean|planted|both] [--cases N]

A model given as `model@N` is the same model with a thinking budget of N tokens (business.yml
`review.lab_thinking_budget`, the lab's own model only): `qwen3.8-flash-next@0,qwen3.8-flash-next@4000,qwen3.8-flash-next@8000`
compares no budget with two.

By hand, before a seat changes. Each model gets the gate's own request
(review.py `ask_gate_model`: the same rubric, one model, no pre-filter, no
fallback) about the same merged changes of data/model-bench-cases.json:

  clean    as they merged. Asking for changes here is work turned away, though
           some of these changes may hold a real fault nobody has found.
  planted  with one fault planted in one added line by code
           (agentlib/defects.py), from a fixed seed, so every model and every
           run sees the same fault. Code judges whether the fault was named.

One JSON line an answer is added to --out; a run again asks only what has no
answer yet. Nothing is written anywhere else and nothing is decided.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import first_pass_replay  # noqa: E402
import review  # noqa: E402
from agentlib import config, defects, responses, verdict  # noqa: E402

CASES = os.path.join(config.repo_root(), "data", "model-bench-cases.json")
MAX_DIFF_CHARS = 200_000


def jobs(cases: list[dict], materials, which: str = "both") -> list[dict]:
    """What is asked: [{id, set, repo, pr, shown, planted}]. A change with no
    line a fault takes has no planted twin."""
    out = []
    for case in cases:
        name, shown = f"{case['repo']}#{case['pr']}", materials(case)
        if which != "planted":
            out.append({"id": name, "set": "clean", "repo": case["repo"], "pr": case["pr"], "shown": shown, "planted": None})
        found = defects.plant(shown["diff"], defects.seed(name, "model-bench")) if which != "clean" else None
        if found:
            out.append({"id": f"{name}~planted", "set": "planted", "repo": case["repo"], "pr": case["pr"], "shown": {**shown, "diff": found[0]}, "planted": found[1]})
    return out


def ask(cfg, model: str, job: dict, key: str) -> dict:
    shown = job["shown"]
    prompt = review.final_prompt(review.build_prompt(cfg, job["repo"], f"Replay of {job['repo']}#{job['pr']}.", f"#{job['pr']}", "", "", shown["title"], shown["body"],
                                                     shown["diff"][:MAX_DIFF_CHARS], [], changed=shown["changed"]))
    # `model@N`: the same model, its thinking budget N (business.yml `review.lab_thinking_budget`; 0, none).
    name, _, budget = model.partition("@")
    asked_cfg = dataclasses.replace(cfg, review_lab_thinking_budget=int(budget)) if budget else cfg
    began = time.monotonic()
    before = dict(review.LAST_TOKENS)
    status, note, answer = review.ask_gate_model(asked_cfg, name, prompt, key, began + review.GATE_TOTAL_SECONDS)
    result = verdict.evaluate(answer, status, note, changed=shown["changed"]) if status == "ok" else {"verdict": "unavailable", "reasons": []}
    row = {"model": model, "id": job["id"], "set": job["set"], "verdict": result["verdict"], "seconds": round(time.monotonic() - began, 1), "note": note[:200],
           # What the request did (review.py `attempt_facts`): how it ended, seconds to its first word, thinking and answer.
           **review.attempt_facts(review.attempt_end(status, note, review.LAST_ATTEMPT), review.LAST_ATTEMPT),
           "tokens": {k: n - before.get(k, 0) for k, n in review.LAST_TOKENS.items() if n > before.get(k, 0)}}
    if job["planted"]:
        row["fault"] = defects.judge(result["verdict"], result.get("reasons") or [], job["planted"])
    return row


def score(rows: list[dict]) -> dict:
    """{model: {clean, passed, planted, named, approved, no_answer, seconds}}:
    each model's last answer to each job."""
    last: dict = {}
    for row in rows:
        last[(row["model"], row["id"])] = row
    out: dict = {}
    for row in last.values():
        s = out.setdefault(row["model"], {"clean": 0, "passed": 0, "planted": 0, "named": 0, "approved": 0, "no_answer": 0, "times": [], "thinking": []})
        if isinstance((row.get("tokens") or {}).get("reasoning"), int):
            s["thinking"].append(row["tokens"]["reasoning"])
        if row["verdict"] not in ("approve", "request_changes"):
            s["no_answer"] += 1
            continue
        s["times"].append(row["seconds"])
        if row["set"] == "clean":
            s["clean"] += 1
            s["passed"] += row["verdict"] == "approve"
        else:
            s["planted"] += 1
            s["named"] += row.get("fault") == "caught"
            s["approved"] += row.get("fault") == "missed"
    for s in out.values():
        times, thinking = s.pop("times"), s.pop("thinking")
        s["seconds"] = statistics.median(times) if times else None
        s["thinking"] = statistics.median(thinking) if thinking else None
    return out


def table(scores: dict) -> str:
    lines = ["| Model | Named the planted fault | Approved the faulty change | Passed the clean change | No answer | Median seconds | Median thinking tokens |",
             "|---|---|---|---|---|---|---|"]
    for model, s in sorted(scores.items(), key=lambda kv: -(kv[1]["named"] / max(1, kv[1]["planted"]))):
        lines.append(f"| `{model}` | {s['named']} of {s['planted']} | {s['approved']} | {s['passed']} of {s['clean']} | {s['no_answer']} | {s['seconds']} | {s.get('thinking')} |")
    return "\n".join(lines)


def read(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--models", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--set", choices=("clean", "planted", "both"), default="both")
    parser.add_argument("--gateway", default="", help="the gateway's address from outside the cluster (default: review.gateway_url)")
    parser.add_argument("--at-once", type=int, default=4)
    parser.add_argument("--cases", type=int, default=0, help="only the first N changes of the set (0: all)")
    args = parser.parse_args(argv)
    key, token = os.environ.get("REVIEW_GATEWAY_KEY", ""), os.environ.get("GH_TOKEN", "")
    if not key or not token:
        print("REVIEW_GATEWAY_KEY and GH_TOKEN are needed", file=sys.stderr)
        return 2
    cfg = config.load()
    if args.gateway:
        cfg = dataclasses.replace(cfg, review_gateway_url=args.gateway.rstrip("/"))
    with open(CASES, encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    cases = cases[:args.cases] if args.cases else cases
    asked = jobs(cases, lambda case: first_pass_replay.materials(cfg.org, case, token), args.set)
    answered = {(r["model"], r["id"]) for r in read(args.out) if r["verdict"] in ("approve", "request_changes")}
    todo = [(model, job) for job in asked for model in args.models.split(",") if (model, job["id"]) not in answered]
    lock = threading.Lock()

    def one(pair):
        row = ask(cfg, pair[0], pair[1], key)
        with lock, open(args.out, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    with concurrent.futures.ThreadPoolExecutor(max(1, args.at_once)) as pool:
        list(pool.map(one, todo))
    print(table(score(read(args.out))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
