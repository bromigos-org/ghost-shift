#!/usr/bin/env python3
"""Report gateway usage for two completions from one saved correction case."""

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import urlopen

from agentlib.localmodel import _post


def main(argv=None, *, opener=urlopen) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path, help="JSON object with prefix and correction strings")
    parser.add_argument("--gateway", required=True, help="authorized gateway base URL")
    parser.add_argument("--model", required=True, help="gateway model for both arms")
    args = parser.parse_args(argv)
    key = os.environ.get("REVIEW_GATEWAY_KEY", "").strip()
    if not key:
        print("REVIEW_GATEWAY_KEY is required", file=sys.stderr)
        return 2

    try:
        case = json.loads(args.case.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("cannot read the replay case as JSON", file=sys.stderr)
        return 2
    if not isinstance(case, dict) or not all(
        isinstance(case.get(field), str) and case[field].strip() for field in ("prefix", "correction")
    ):
        print("the replay case needs a nonempty prefix and correction", file=sys.stderr)
        return 2

    endpoint = args.gateway.rstrip("/") + "/v1/chat/completions"
    result = {}
    for arm, prompt in (("without", case["prefix"]), ("with", case["prefix"] + "\n\n" + case["correction"])):
        body = {"model": args.model, "temperature": 0, "messages": [{"role": "user", "content": prompt}]}
        try:
            reply = _post(endpoint, key, body, 120, opener)
        except HTTPError as error:
            error.close()
            print(f"{arm}: gateway refused the request (HTTP {error.code})", file=sys.stderr)
            return 2
        except (OSError, ValueError):
            print(f"{arm}: gateway response unavailable", file=sys.stderr)
            return 2
        usage = reply.get("usage") if isinstance(reply, dict) else None
        if not isinstance(usage, dict) or any(
            type(usage.get(field)) is not int or usage[field] < 0
            for field in ("prompt_tokens", "completion_tokens", "total_tokens")
        ):
            print(f"{arm}: gateway did not report valid token usage", file=sys.stderr)
            return 2
        result[arm] = {"usage": usage}

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
