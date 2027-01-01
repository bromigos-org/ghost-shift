#!/usr/bin/env python3
"""The jobs doctor: every registered job's live model and the room left on its plan.

    python3 scripts/job_doctor.py [--feed feed.json] [--json]

Reads schedules/, business.yml and policy.yml from this checkout, and the
status feed when given (the tick's feed.json, or the broker's GET /v1/feed
answer for one business). Changes nothing. The rules are agentlib/jobdoctor.py.

Exit codes (docs/cli.md): 0 the table, 1 a job whose model cannot be worked
out (named in its row), 2 a bad option or a file that does not load.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, jobdoctor, policy, schedules  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Each registered job's live model and remaining capacity.")
    parser.add_argument("--feed", help="the status feed: the tick's feed.json, or the broker's /v1/feed answer for one business")
    parser.add_argument("--business", default=os.path.join(ROOT, "business.yml"), help="business.yml (default: this checkout's)")
    parser.add_argument("--policy", default=os.path.join(ROOT, "policy.yml"), help="policy.yml (default: this checkout's)")
    parser.add_argument("--schedules", default=os.path.join(ROOT, "schedules"), help="the jobs' folder (default: this checkout's schedules/)")
    parser.add_argument("--json", action="store_true", help="print the rows as JSON instead of a table")
    args = parser.parse_args(argv)
    try:
        cfg = config.load(args.business, need_timezone=False)
        max_age = policy.load(args.policy).claude_order("max_age_hours")
        jobs = schedules.load_all(args.schedules)
        feed = None
        if args.feed:
            with open(args.feed, encoding="utf-8") as handle:
                feed = jobdoctor.feed_of(json.load(handle))
    except (OSError, ValueError) as error:
        # ConfigError, PolicyError, ScheduleError, FeedError and bad JSON are ValueErrors.
        print(f"job_doctor: {error}", file=sys.stderr)
        return 2
    found = jobdoctor.rows(jobs, cfg, feed, max_age)
    if args.json:
        print(json.dumps([dataclasses.asdict(r) for r in found], indent=2))
    else:
        sys.stdout.write(jobdoctor.table(found))
    return 1 if any(r.path == "error" for r in found) else 0


if __name__ == "__main__":
    sys.exit(main())
