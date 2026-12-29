#!/usr/bin/env python3
"""Read a company hub live widget now and print it (docs/hub.md,
"Live widgets"): `GITHUB_TOKEN=... python3 scripts/hub_total.py --org ORG`
(`GITHUB_API_URL`, as GitHub Actions sets it, for another GitHub API address).
`--widget issues` reads the open issues, `--widget merged` the pull requests
merged in the last seven days; the default, the open pull requests.

Prints the widget's line; with `--json`, the widget itself. Exits 0 when the
read was good and 1 when the source failed (the line says why), so a caller
never takes a failed read for a zero."""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import github, hubtotal  # noqa: E402

READERS = {"pull_requests": hubtotal.read, "issues": hubtotal.read_issues, "merged": hubtotal.read_merged}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--org", required=True, help="the business's GitHub organisation")
    parser.add_argument("--widget", choices=sorted(READERS), default="pull_requests",
                        help="which widget to read (default: pull_requests)")
    parser.add_argument("--json", action="store_true", help="print the widget as JSON")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("No GitHub token: set GITHUB_TOKEN.", file=sys.stderr)
        return 2
    api = os.environ.get("GITHUB_API_URL") or "https://api.github.com"
    widget = READERS[args.widget](github.GitHub(token, api=api), args.org)
    print(json.dumps(widget, indent=2) if args.json else hubtotal.show(widget))
    return 0 if widget["state"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
