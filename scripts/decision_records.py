#!/usr/bin/env python3
"""Decision records by clause (control#1298, GS-473, ticket 967;
agentlib/decisions.py; docs/decisions/README.md, "Clauses").

    python3 scripts/decision_records.py page [--counts FILE] [--out FILE]
    python3 scripts/decision_records.py delta CLAUSE_ID --text-file FILE --id NEW_ID --who WHO --date YYYY-MM-DD [--title TITLE]

`page` writes the records in force as one HTML page: each clause an element
whose `id` is the clause's id, with the times the gate said it helped and
misled beside it. The counts come from a corrections job's `_corrections.json`
(its `clauses`) or a file {clause id: {helped, misled}}; without one every
counter is 0.

`delta` writes the record that supersedes a clause's record with that one
clause changed, into docs/decisions/, turns the old record's status line to
`superseded by` (the one line a record ever changes), and prints the new
record's path: the corrections
job's smallest edit, made by code, never a rewrite of the whole file. A
person or a ghost commits it like any record. Nothing is fetched.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import decisions  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _counts(path: str) -> tuple[dict, str]:
    if not path:
        return {}, ""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict) and isinstance(data.get("clauses"), list):
        window = data.get("window") or {}
        since, until = window.get("since"), window.get("until")
        return ({row["id"]: row for row in data["clauses"] if isinstance(row, dict) and isinstance(row.get("id"), str)},
                f"from {since} to {until}" if since and until else "")
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if isinstance(v, dict)}, ""
    raise SystemExit(f"{path}: neither a corrections file nor {{clause id: {{helped, misled}}}}")


def _slug(title: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", title.lower()))[:60].strip("-") or "record"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Decision records by clause")
    parser.add_argument("--folder", default=os.path.join(ROOT, decisions.FOLDER))
    sub = parser.add_subparsers(dest="cmd", required=True)
    page = sub.add_parser("page")
    page.add_argument("--counts", default="")
    page.add_argument("--out", default="-")
    change = sub.add_parser("delta")
    change.add_argument("clause")
    change.add_argument("--text-file", required=True)
    change.add_argument("--id", required=True)
    change.add_argument("--who", required=True)
    change.add_argument("--date", required=True)
    change.add_argument("--title", default="")
    args = parser.parse_args(argv)
    records = decisions.read_folder(args.folder)
    if args.cmd == "page":
        counts, window = _counts(args.counts)
        text = decisions.render_html(records, counts, window=window)
        if args.out == "-":
            sys.stdout.write(text)
        else:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(text)
        return 0
    found = decisions.CLAUSE_ID_RE.fullmatch(args.clause)
    record = next((r for r in records if found and r["id"] == found.group(1)), None)
    if record is None:
        print(f"no record for clause {args.clause} in {args.folder}", file=sys.stderr)
        return 2
    if record not in decisions.in_force(records):
        print(f"{record['id']} is superseded: change the record in force instead", file=sys.stderr)
        return 2
    with open(args.text_file, encoding="utf-8") as handle:
        replacement = handle.read()
    try:
        text = decisions.delta(record, args.clause, replacement, args.id, args.who, args.date, args.title)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    name = f"{args.id}-{_slug(args.title or record['title'])}.md"
    if decisions.parse(name, text) is None:
        print("the new record would not parse; nothing written", file=sys.stderr)
        return 2
    path = os.path.join(args.folder, name)
    if os.path.exists(path):
        print(f"{path} is there already", file=sys.stderr)
        return 2
    old = next((n for n in sorted(os.listdir(args.folder)) if n.startswith(record["id"] + "-") and decisions.FILE_RE.match(n)), None)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    if old:
        # The old record: only its status line changes (docs/decisions/README.md, "Never rewritten").
        full = os.path.join(args.folder, old)
        with open(full, encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        lines = [f"Status: superseded by {args.id} ({args.who.strip()}, {args.date})" if line.startswith("Status: accepted") else line for line in lines]
        with open(full, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
