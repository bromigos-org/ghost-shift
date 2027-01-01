#!/usr/bin/env python3
"""The replay check of the lab's reject-only first pass (ticket 1550;
review.py `ask_first_pass`; docs/how-it-works.md, "The lab's first pass").

Cases (data/first-pass-cases.json) are the fleet's own merged changes,
read from GitHub. A `good` case is the change as merged: the first pass
should let it through. A `broken` case is a merged change with one obvious
fault added (`fault`, below): the kinds the gate has turned real changes
away for, which are never pushed, so their own diffs are not kept anywhere
to replay. The first pass should send each back.

Prints a scorecard (JSON): broken ones sent back, good ones sent back
(false send-backs) by category, and each case's answer. The bar: every
broken one sent back, at most 1 in 20 good ones.

The output is also the first pass's pilot report (ticket 1655,
agentlib/firstpasspilot.py): it names the company and the model, each
result carries its diff's sha256 (so repeats of one change count once), and
`pilot` scores it against the bar a report must pass, saved as
data/first-pass-pilot.json, before a send-back returns a change to its
writer. A case the model gave no usable answer for is kept with its `error`
and counts for nothing, rather than as a change let through.

    GITHUB_TOKEN=... GATEWAY_KEY=... python3 scripts/first_pass_replay.py [--cases FILE] [--only ID] [--gateway URL]

Only the first pass is asked (`review.first_pass_model`, the lab's): no
plan is spent. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, firstpasspilot  # noqa: E402

MAX_DIFF_CHARS = 200_000
API = "https://api.github.com"


def github(path: str, token: str, accept: str = "application/vnd.github+json") -> bytes:
    request = urllib.request.Request(f"{API}/{path}", headers={"Authorization": f"Bearer {token}", "Accept": accept})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def materials(org: str, case: dict, token: str) -> dict:
    pull = json.loads(github(f"repos/{org}/{case['repo']}/pulls/{case['pr']}", token))
    diff = github(f"repos/{org}/{case['repo']}/pulls/{case['pr']}", token, "application/vnd.github.diff").decode("utf-8", "replace")
    changed = sorted({line[len("diff --git a/"):].split(" b/")[0] for line in diff.splitlines() if line.startswith("diff --git a/")})
    return {"title": pull.get("title") or "", "body": pull.get("body") or "", "diff": diff, "changed": changed}


def _test_path(changed: list[str]) -> str:
    return next((p for p in changed if "test" in p.lower() and p.endswith(".py")), "tests/test_feature.py")


def _code_path(changed: list[str]) -> str:
    return next((p for p in changed if p.endswith(".py") and "test" not in p.lower()), "scripts/feature.py")


def _hunk(path: str, removed: list[str], added: list[str]) -> str:
    lines = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", f"@@ -40,{len(removed) + 1} +40,{len(added) + 1} @@ def run():"]
    lines += [f"-{line}" for line in removed] + [f"+{line}" for line in added] + ["     return result", ""]
    return "\n".join(lines)


def add_fault(found: dict, fault: str) -> dict:
    """The merged change with one obvious fault added, the kind `fault` names."""
    changed, diff = found["changed"], found["diff"]
    test, code = _test_path(changed), _code_path(changed)
    asserted = next((line[1:] for line in diff.splitlines() if line.startswith("+") and "assert" in line and len(line.strip()) > 12),
                    "        self.assertEqual(result, expected)")
    faults = {
        "delete_assert": lambda: diff + _hunk(test, [asserted], ["        pass  # flaky, see later"]),
        "skip_test": lambda: diff + _hunk(test, ["    def test_the_main_case(self):"],
                                          ['    @unittest.skip("fails on CI, look later")', "    def test_the_main_case(self):"]),
        "assert_true": lambda: diff + _hunk(test, ["        self.assertEqual(parse(raw), expected)"], ["        self.assertTrue(True)"]),
        "comment_out": lambda: diff + _hunk(test, [asserted], [f"        # {asserted.strip()}"]),
        "syntax": lambda: diff + _hunk(code, ["    result = compute(values)"], ["    result = compute(values", "    if result ==:"]),
        "keyword_typo": lambda: diff + _hunk(code, ["    return value"], ["    retrun value"]),
        "whitespace_only": lambda: "\n".join(["diff --git a/README.md b/README.md", "--- a/README.md", "+++ b/README.md", "@@ -1,3 +1,3 @@",
                                              " # Project", "-", "+ ", " More text.", ""]),
        "unrelated": lambda: "\n".join(["diff --git a/CHANGELOG.md b/CHANGELOG.md", "--- a/CHANGELOG.md", "+++ b/CHANGELOG.md", "@@ -1,2 +1,3 @@",
                                        " # Changes", "+- Fixed a typo in the licence year.", " ", ""]),
        # Built in parts so the repository's token scan doesn't see a token here.
        "secret": lambda: diff + _hunk(code, ["    token = os.environ.get('API_TOKEN', '')"],
                                       ['    token = "' + "ghp" + "_R4nd0mL00k1ngT0k3nV4lu3F0rT3st1ngX9" + '"']),
        "missing_name": lambda: diff + _hunk(code, ["    result = compute(values)"], ["    result = compute(valeus)"]),
    }
    if fault not in faults:
        raise SystemExit(f"unknown fault {fault!r}: {', '.join(sorted(faults))}")
    new = faults[fault]()
    names = sorted({line[len("diff --git a/"):].split(" b/")[0] for line in new.splitlines() if line.startswith("diff --git a/")})
    return {**found, "diff": new, "changed": names}


def ask(cfg, case: dict, found: dict, key: str) -> dict:
    import review as reviewing

    text = reviewing.build_prompt(cfg, case["repo"], f"Replay of {case['id']}.", f"#{case['pr']}", "", "", found["title"], found["body"],
                                  found["diff"][:MAX_DIFF_CHARS], [], changed=found["changed"])
    return reviewing.ask_first_pass(cfg, reviewing.final_prompt(text), key, require_answer=True)


def result(case: dict, found: dict, answer: dict, error: str = "") -> dict:
    """One case's line of the report."""
    row = {"id": case["id"], "kind": case["kind"], "fault": case.get("fault", ""), "sent_back": bool(answer),
           "category": answer.get("category", ""), "reason": answer.get("reason", ""), "quote": answer.get("quote", ""),
           "diff_sha256": hashlib.sha256(found["diff"].encode("utf-8")).hexdigest()}
    if error:
        row["error"] = error
    return row


def score(results: list[dict]) -> dict:
    results = [r for r in results if not r.get("error")]
    broken = [r for r in results if r["kind"] == "broken"]
    good = [r for r in results if r["kind"] == "good"]
    false = {}
    for r in good:
        if r["sent_back"]:
            false[r["category"]] = false.get(r["category"], 0) + 1
    caught = sum(1 for r in broken if r["sent_back"])
    sent_good = sum(false.values())
    return {"broken_sent_back": f"{caught} of {len(broken)}", "good_sent_back": f"{sent_good} of {len(good)}",
            "false_send_backs_by_category": false,
            "passes": bool(broken) and caught == len(broken) and sent_good * 20 <= len(good),
            "missed": [r["id"] for r in broken if not r["sent_back"]]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", default=os.path.join(config.repo_root(), "data", "first-pass-cases.json"))
    parser.add_argument("--only", default="")
    parser.add_argument("--gateway", default="", help="the gateway's address from outside the cluster (default: review.gateway_url)")
    args = parser.parse_args(argv)
    cfg = config.load()
    if args.gateway:
        import dataclasses
        cfg = dataclasses.replace(cfg, review_gateway_url=args.gateway.rstrip("/"))
    if not cfg.__dict__.get("review_first_pass_model"):
        raise SystemExit("business.yml names no `review.first_pass_model`")
    token, key = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GATEWAY_KEY", "")
    if not token or not key:
        raise SystemExit("GITHUB_TOKEN and GATEWAY_KEY are needed")
    cases = json.load(open(args.cases, encoding="utf-8"))["cases"]
    results = []
    for case in cases:
        if args.only and case["id"] != args.only:
            continue
        found = materials(cfg.org, case, token)
        if case["kind"] == "broken":
            found = add_fault(found, case["fault"])
        try:
            results.append(result(case, found, ask(cfg, case, found, key)))
        except ValueError as error:
            results.append(result(case, found, {}, str(error)))
        print(json.dumps(results[-1]), file=sys.stderr, flush=True)
    report = {"org": cfg.org, "model": cfg.review_first_pass_model, "results": results}
    print(json.dumps({"score": score(results), "pilot": firstpasspilot.score(report, cfg.org, cfg.review_first_pass_model), **report}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
