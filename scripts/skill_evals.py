#!/usr/bin/env python3
"""Compare a skill's correction cases on the base and the head of a change
(ticket 6775, control#7063; the evaluator control#6393 asks for).

A lesson the fleet learned from a correction keeps the example that taught
it: a stored correction case, in data/skill-cases.json. When a change edits
that skill or knowledge file, this command asks the model each case three
times with the file as it is on the base commit and three times with the
file as it is on the head, grades every answer by plain literal checks, and
prints the two pass rates side by side. A head that drops the lesson shows
as a lower head rate. It is a report: it never fails a change.

    REVIEW_GATEWAY_KEY=... python3 scripts/skill_evals.py \\
        --base <sha> --head <sha> --gateway <url> --model <name> [--json]

What it trusts, so a pull request's own code is never run:

* The cases come from the **base** commit only. A head that rewrites its
  cases to pass is not read.
* The head is read only as **git blobs** (`git show <sha>:<path>`), as
  text for the prompt. Nothing is checked out, imported or executed; the
  checkout stays where it is.
* Checks are **literals** (`contains`, `absent`): no pattern from any file
  is ever compiled or run.

data/skill-cases.json:

    {"version": 1,
     "cases": [{"id": "retry-in-seconds",            # unique
                "file": "path/to/SKILL.md",           # the skill or knowledge file
                "source": "ticket 123",                # the correction it came from
                "input": "the original input",
                "checks": [{"contains": "seconds"}, {"absent": "minutes"}]}]}

A run passes when its answer holds every `contains` and no `absent`. A run
the gateway did not answer counts as not passed, and the report names why
in one sanitized word (`http_<code>`, `timeout`, `unreachable`,
`not_a_completion`), never the gateway's text.

The request is localmodel's OpenAI-compatible chat completion
(scripts/agentlib/localmodel.py `_post`): the file's text as the system
message, the case's input as the user message, the model's own sampling
(runs may differ; that is why there are three).

Exit 0 with the report; 2 when the input is refused (no key, a commit that
is not one, a cases file out of shape). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from agentlib.localmodel import _post

CASES_FILE = "data/skill-cases.json"
RUNS = 3
TIMEOUT = 120
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_PATH = re.compile(r"^[A-Za-z0-9._/+-]{1,255}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")


class Refused(Exception):
    """Input the evaluator will not report on."""


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=False)


def commit(repo: str, ref: str) -> str:
    """The full commit id `ref` names, or Refused."""
    if not ref or ref.startswith("-"):
        raise Refused(f"not a commit: {ref!r}")
    done = git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")
    sha = done.stdout.strip()
    if done.returncode != 0 or not _SHA.match(sha):
        raise Refused(f"not a commit: {ref!r}")
    return sha


def blob(repo: str, sha: str, path: str) -> str | None:
    """The file's text at that commit, or None when it is not there."""
    if git(repo, "cat-file", "-e", f"{sha}:{path}").returncode != 0:
        return None
    done = git(repo, "show", f"{sha}:{path}")
    if done.returncode != 0:
        raise Refused(f"cannot read {path} at {sha[:12]}")
    return done.stdout


def load_cases(text: str | None) -> list[dict]:
    """The stored cases, checked for shape; Refused when out of shape."""
    if text is None:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        raise Refused(f"{CASES_FILE} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("cases"), list):
        raise Refused(f"{CASES_FILE} needs version 1 and a list of cases")
    seen, out = set(), []
    for case in data["cases"]:
        if not isinstance(case, dict) or set(case) - {"id", "file", "source", "input", "checks"}:
            raise Refused("a case has unknown keys or is not an object")
        cid, path, given, checks = case.get("id"), case.get("file"), case.get("input"), case.get("checks")
        if not isinstance(cid, str) or not _ID.match(cid) or cid in seen:
            raise Refused(f"a case id is missing, out of shape or repeated: {cid!r}")
        seen.add(cid)
        if not isinstance(path, str) or not _PATH.match(path) or ".." in path.split("/") or path.startswith("/"):
            raise Refused(f"case {cid}: the file is not a plain repository path")
        if not isinstance(case.get("source"), str) or not case["source"].strip():
            raise Refused(f"case {cid}: no source (the correction it came from)")
        if not isinstance(given, str) or not given.strip():
            raise Refused(f"case {cid}: no input")
        if not isinstance(checks, list) or not checks:
            raise Refused(f"case {cid}: no checks")
        for check in checks:
            if (not isinstance(check, dict) or len(check) != 1 or next(iter(check)) not in ("contains", "absent")
                    or not isinstance(next(iter(check.values())), str) or not next(iter(check.values()))):
                raise Refused(f"case {cid}: a check must be one nonempty literal, contains or absent")
        out.append(case)
    return out


def passes(answer: str, checks: list[dict]) -> bool:
    for check in checks:
        if "contains" in check and check["contains"] not in answer:
            return False
        if "absent" in check and check["absent"] in answer:
            return False
    return True


def ask(endpoint: str, key: str, model: str, system: str, given: str, opener) -> tuple[str | None, str]:
    """One run: (the answer's text, "") or (None, a sanitized reason)."""
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": given}]}
    try:
        reply = _post(endpoint, key, body, TIMEOUT, opener)
    except HTTPError as error:
        error.close()
        return None, f"http_{error.code}"
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except (URLError, OSError):
        return None, "unreachable"
    except ValueError:
        return None, "not_a_completion"
    try:
        text = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None, "not_a_completion"
    if not isinstance(text, str):
        return None, "not_a_completion"
    return text, ""


def side(endpoint, key, model, text, case, runs, opener) -> dict:
    """One case on one side: its runs, how many passed, and why any did not answer."""
    if text is None:
        return {"present": False, "passed": 0, "runs": 0, "errors": []}
    passed, errors = 0, []
    for _ in range(runs):
        answer, why = ask(endpoint, key, model, text, case["input"], opener)
        if answer is None:
            errors.append(why)
        elif passes(answer, case["checks"]):
            passed += 1
    return {"present": True, "passed": passed, "runs": runs, "errors": errors}


def evaluate(repo: str, base: str, head: str, *, gateway: str, key: str, model: str, runs: int = RUNS, opener=urlopen) -> dict:
    """The report, as data: every stored case of a file the change touches."""
    base, head = commit(repo, base), commit(repo, head)
    cases = load_cases(blob(repo, base, CASES_FILE))
    done = git(repo, "diff", "--name-only", "--no-renames", "-z", base, head, "--")
    if done.returncode != 0:
        raise Refused("cannot list the files the change touches")
    changed = set(filter(None, done.stdout.split("\0")))
    endpoint = gateway.rstrip("/") + "/v1/chat/completions"
    texts: dict = {}
    rows = []
    for case in cases:
        path = case["file"]
        if path not in changed:
            continue
        if path not in texts:
            texts[path] = (blob(repo, base, path), blob(repo, head, path))
        before, after = texts[path]
        rows.append({"id": case["id"], "file": path, "source": case["source"],
                     "base": side(endpoint, key, model, before, case, runs, opener),
                     "head": side(endpoint, key, model, after, case, runs, opener)})
    return {"base": base, "head": head, "model": model, "runs": runs, "cases": rows}


def _rate(result: dict) -> str:
    if not result["present"]:
        return "no file"
    text = f"{result['passed']}/{result['runs']}"
    if result["errors"]:
        text += " (no answer: " + ", ".join(sorted(set(result["errors"]))) + ")"
    return text


def markdown(report: dict) -> str:
    """The report as a pull request comment's text."""
    lines = ["### Correction cases", "",
             f"Base `{report['base'][:12]}`, head `{report['head'][:12]}`, model `{report['model']}`, "
             f"{report['runs']} runs a case on each side. Report only: this never blocks a change.", ""]
    if not report["cases"]:
        lines.append("No file this change touches has stored correction cases.")
        return "\n".join(lines) + "\n"
    lines += ["| Case | File | Correction | Base | Head |", "| --- | --- | --- | ---: | ---: |"]
    for row in report["cases"]:
        flag = " ⬇" if row["head"]["passed"] < row["base"]["passed"] else ""
        lines.append(f"| {row['id']} | `{row['file']}` | {row['source']} | {_rate(row['base'])} | {_rate(row['head'])}{flag} |")
    lower = sum(1 for row in report["cases"] if row["head"]["passed"] < row["base"]["passed"])
    lines += ["", f"{lower} of {len(report['cases'])} cases pass less often on the head than on the base."]
    return "\n".join(lines) + "\n"


def main(argv=None, *, opener=urlopen) -> int:
    parser = argparse.ArgumentParser(description="Compare a skill's correction cases on the base and head of a change.")
    parser.add_argument("--base", required=True, help="the commit the change starts from (trusted: its cases are used)")
    parser.add_argument("--head", required=True, help="the change's commit (read as text only)")
    parser.add_argument("--gateway", required=True, help="authorized gateway base URL")
    parser.add_argument("--model", required=True, help="the model for every run, on both sides")
    parser.add_argument("--repo", default=".", help="the repository (default: the current directory)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    key = os.environ.get("REVIEW_GATEWAY_KEY", "").strip()
    if not key:
        print("REVIEW_GATEWAY_KEY is required", file=sys.stderr)
        return 2
    try:
        report = evaluate(args.repo, args.base, args.head, gateway=args.gateway, key=key, model=args.model, opener=opener)
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else markdown(report), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
