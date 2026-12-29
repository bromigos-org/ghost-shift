#!/usr/bin/env python3
"""The replay of the shift doctor's overlap warning (ticket 2413;
docs/shift-doctor.md, "Corrections that target the same check").

Each case of the fixture is one doctor run's pending corrections, as its
checks make them (`agentlib/doctor.py` `Finding`: an unknown field is
refused), with the groups a person labelled as targeting the same check
(`known_overlaps`). The replay renders each case's receipt twice, as it was
before the warning and as it is now, and reads back what each receipt says
(the section found by its heading line alone). It prints, before and after,
how many known overlaps the receipts surface and how many flagged pairs are
not a known overlap (pairs on different checks), and whether the rest of
every receipt is unchanged.

    python3 scripts/doctor_overlaps.py replay tests/fixtures/doctor/overlap-cases.json

Exit 1 when a pair on different checks is flagged or the rest of a receipt
changed; 2 for a fixture it cannot read. No network, standard library only.

Past proposals (ticket 4223, control#6426). `collect` turns the doctor's past
digests, saved as GitHub returns an issue (`number`, `html_url`, `body`,
`created_at`: one object or a list), into a source-linked export in the
fixture's format: one case per digest that proposed a correction, each
proposal a `Finding` rebuilt from the receipt's lines, with the digest's
address and the proposal's line in `sources`. A receipt shows no finding's
key and a commit only by 12 characters, so a target is rebuilt only where the
receipt names it exactly (one run's address for a rerun or cancel, the
workflow's path for a rearm); any other proposal is kept with `exact: false`
and is never grouped. Every case comes out `labelled: false`, and `replay`
refuses it until `label` records the groups a labeller found (or none):

    python3 scripts/doctor_overlaps.py collect digests.json -o export.json --by <who>
    python3 scripts/doctor_overlaps.py label export.json --case control#6444 --group KEY,KEY --by <who>
    python3 scripts/doctor_overlaps.py label export.json --case control#6444 --none --by <who>
    python3 scripts/doctor_overlaps.py replay export.json

Reading the digests needs the control repository's private records, so the
collecting and the labelling are an authorized agent's (CR-1); CI runs these
over a local fixture only (CR-65), never as historical evidence.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import doctor  # noqa: E402


def load(path: str) -> list[dict]:
    """The fixture's cases, each with its findings made into the doctor's
    own `Finding`s. A case that is not one raises ValueError."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("the fixture has no `cases` list")
    out = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not isinstance(case.get("findings"), list):
            raise ValueError(f"a case needs an `id` and a `findings` list: {str(case)[:120]}")
        try:
            findings = [doctor.Finding(**item) for item in case["findings"]]
        except TypeError as error:
            raise ValueError(f"case {case['id']}: a finding the doctor would not make: {error}") from error
        keys = {f.key for f in findings}
        known = case.get("known_overlaps") or []
        if not all(isinstance(g, list) and len(g) > 1 and set(g) <= keys for g in known):
            raise ValueError(f"case {case['id']}: each known overlap names two or more of its findings' keys")
        if case.get("labelled") is False:
            raise ValueError(f"case {case['id']}: not labelled yet (`label` records its overlap groups, or that it has none)")
        out.append({"id": case["id"], "mode": str(case.get("mode") or "observe"), "problems": list(case.get("problems") or []),
                    "findings": findings, "known": [set(g) for g in known]})
    return out


def without_section(text: str) -> str:
    """A receipt with its overlap section taken out: the blank line before
    its heading (the heading alone on its line), the heading, and every line
    up to the section's last non-blank one before the next heading or the
    end. Every other character is kept as it was, line endings after the
    section too; a receipt with no such section is returned unchanged."""
    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == doctor.OVERLAP_HEADING), None)
    if start is None:
        return text
    stop = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    last = max(i for i in range(start, stop) if lines[i].strip())
    if start > 0 and lines[start - 1] == "":
        start -= 1
    return "\n".join(lines[:start] + lines[last + 1:])


def score(receipt: str, known: list[set]) -> tuple[int, int]:
    """(known overlaps the receipt surfaces, flagged pairs that are no
    known overlap): a known group is surfaced when one flagged group holds
    all its findings."""
    flagged = [set(group) for group in doctor.receipt_overlaps(receipt)]
    surfaced = sum(1 for group in known if any(group <= shown for shown in flagged))
    wrong = sum(1 for shown in flagged for a, b in itertools.combinations(sorted(shown), 2)
                if not any({a, b} <= group for group in known))
    return surfaced, wrong


def replay(cases: list[dict]) -> dict:
    total = sum(len(case["known"]) for case in cases)
    result = {"cases": len(cases), "known": total, "before": [0, 0], "after": [0, 0], "unchanged": True, "per_case": []}
    for case in cases:
        findings = case["findings"]
        decided = [f.as_dict() for f in findings]
        outcomes = {f.key: f"would: {f.action}" for f in findings if f.action != "none"}
        before = doctor.render_receipt(findings, case["mode"], dict(outcomes), case["problems"], warn_overlaps=False)
        after = doctor.render_receipt(findings, case["mode"], dict(outcomes), case["problems"])
        same = without_section(after) == before and [f.as_dict() for f in findings] == decided
        result["unchanged"] = result["unchanged"] and same
        was, now = score(before, case["known"]), score(after, case["known"])
        for side, got in (("before", was), ("after", now)):
            result[side] = [result[side][0] + got[0], result[side][1] + got[1]]
        result["per_case"].append({"id": case["id"], "known": len(case["known"]), "before": was, "after": now, "unchanged": same})
    return result

# ------------------------------------------------------------- past proposals

EXPORT_FORMAT = "shift-doctor-proposals/1"
# The corrections a receipt can propose: the actions `doctor.correction_target` names a check for.
CORRECTIONS = ("rerun", "cancel", "dispatch", "rearm")
# The receipt's heading (agentlib/doctor.py `_receipt`) and a finding's first line (`_finding_md`).
RECEIPT_HEAD = re.compile(r"^## Shift doctor: (\d+) finding\(s\), mode `([a-z_]+)`$")
FINDING_HEAD = re.compile(r"^- \*\*(.*)\*\* \(([a-z0-9_]+), (block|slow|info); action: (.+)\)$")
RUN_LINK = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]*)\b")
WORKFLOW_LINK = re.compile(r"\[`([^`]+)`\]\(https://github\.com/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)/actions/workflows/[^)]+\)")
ISSUE_LINK = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)$")
# The receipt's words for an action, back to the action (the doctor's own table).
ACTIONS_BY_WORDS = {words: action for action, words in doctor._ACTION_WORDS.items()}


def read_digests(path: str) -> list[dict]:
    """The saved digests: GitHub's issue objects (REST "Get an issue":
    `number`, `html_url`, `body`, `created_at`), one or a list. One without
    a number, an issue address or a text body raises ValueError."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    items = data if isinstance(data, list) else [data]
    for item in items:
        if (not isinstance(item, dict) or type(item.get("number")) is not int or not isinstance(item.get("body"), str)
                or not ISSUE_LINK.fullmatch(str(item.get("html_url") or "")) or not ISSUE_LINK.fullmatch(item["html_url"]).group(2) == str(item["number"])):
            raise ValueError(f"a digest needs `number`, its issue's `html_url` and a text `body`: {str(item)[:120]}")
    return items


def _rebuilt(action: str, text: str) -> tuple[str, dict, str]:
    """(repo, the Finding's target fields, '' or why not exact) from a
    proposal's title and evidence: only what the receipt names exactly."""
    if action in ("rerun", "cancel"):
        runs = sorted({(m.group(1), int(m.group(2))) for m in RUN_LINK.finditer(text)})
        if len(runs) != 1:
            return "", {}, f"it names {len(runs)} runs, not one"
        repo, run_id = runs[0]
        return repo, {"rerun": {"repo": repo, "run_id": run_id, **({"cancel": True} if action == "cancel" else {})}}, ""
    if action == "rearm":
        flows = sorted({(m.group(2), m.group(1)) for m in WORKFLOW_LINK.finditer(text)})
        if len(flows) != 1:
            return "", {}, f"it names {len(flows)} workflows, not one"
        return flows[0][0], {"rearm": {"path": flows[0][1]}}, ""
    return "", {}, "a receipt does not show the workflow's ref"


def collect_digest(item: dict) -> tuple[dict | None, list[str]]:
    """One digest's case (None when its receipt proposed no correction) and
    what could not be read of it."""
    repo, number = ISSUE_LINK.fullmatch(item["html_url"]).groups()
    case_id, lines = f"{repo}#{number}", item["body"].replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if RECEIPT_HEAD.match(line)), None)
    if start is None:
        return None, [f"{case_id}: no shift doctor receipt in it"]
    said, mode = RECEIPT_HEAD.match(lines[start]).groups()
    blocks: list[tuple[int, re.Match, list[str]]] = []
    current = None                     # the finding whose evidence lines follow, until any other line
    for at in range(start + 1, len(lines)):
        line = lines[at]
        if line.startswith("#") or line.strip() == "---":
            break
        head = FINDING_HEAD.match(line)
        if head:
            current = (at, head, [])
            blocks.append(current)
        elif current and line.startswith("  - "):
            current[2].append(line[4:])
        else:
            current = None
    problems = []
    if len(blocks) != int(said):
        problems.append(f"{case_id}: its receipt says {said} finding(s) and {len(blocks)} were read (the rest is in a part or comment not saved)")
    findings, sources = [], {}
    for index, (at, head, evidence) in enumerate(blocks, 1):
        title, check, severity, words = head.groups()
        action = ACTIONS_BY_WORDS.get(words)
        if action is None:
            problems.append(f"{case_id} line {at + 1}: the action \"{words[:60]}\" is not one the doctor names now")
            continue
        if action not in CORRECTIONS:
            continue
        where, target, inexact = _rebuilt(action, "\n".join([title] + evidence))
        key = f"{check}:{number}:{index}"
        findings.append({"key": key, "check": check, "severity": severity, "title": title, "summary": evidence[0] if evidence else title,
                         "evidence": evidence, "action": action, "repo": where, **target})
        sources[key] = {"url": item["html_url"], "line": at + 1, "exact": not inexact, **({"why_not_exact": inexact} if inexact else {})}
    if not findings:
        return None, problems
    return {"id": case_id, "source": {"url": item["html_url"], "created_at": item.get("created_at") or "", "findings_said": int(said),
                                      "findings_read": len(blocks)},
            "mode": mode, "findings": findings, "sources": sources, "known_overlaps": [], "labelled": False}, problems


def collect(items: list[dict], by: str, now: datetime | None = None) -> tuple[dict, list[str]]:
    cases, problems = [], []
    for item in items:
        case, said = collect_digest(item)
        problems += said
        if case:
            cases.append(case)
    when = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    export = {"format": EXPORT_FORMAT, "about": "Past shift-doctor proposals collected from its digests by scripts/doctor_overlaps.py collect; each "
              "proposal links to its digest and line. Unlabelled until `label` records the overlaps a labeller found.",
              "collected_by": by, "collected_at": when, "digests_read": len(items), "cases": cases}
    return export, problems


def label(export: dict, case_id: str, groups: list[list[str]], by: str, now: datetime | None = None) -> dict:
    """The export with one case's overlap groups as a labeller found them
    (none when `groups` is empty). A key not in that case, a group of fewer
    than two or a key in two groups raises ValueError."""
    if not isinstance(export, dict) or export.get("format") != EXPORT_FORMAT:
        raise ValueError(f"not a {EXPORT_FORMAT} export")
    case = next((c for c in export.get("cases") or [] if isinstance(c, dict) and c.get("id") == case_id), None)
    if case is None:
        raise ValueError(f"the export has no case {case_id}")
    keys = {f.get("key") for f in case.get("findings") or [] if isinstance(f, dict)}
    seen: set = set()
    for group in groups:
        if len(set(group)) < 2:
            raise ValueError(f"a group names two or more proposals: {','.join(group)}")
        if not set(group) <= keys:
            raise ValueError(f"case {case_id} has no proposal {', '.join(sorted(set(group) - keys))}")
        if seen & set(group):
            raise ValueError(f"a proposal is in two groups: {', '.join(sorted(seen & set(group)))}")
        seen |= set(group)
    case["known_overlaps"] = [sorted(set(group)) for group in groups]
    case["labelled"] = True
    case["labelled_by"] = by
    case["labelled_at"] = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return export


def _write(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")


def collect_main(args) -> int:
    try:
        items = [item for path in args.digests for item in read_digests(path)]
    except (OSError, ValueError) as error:
        print(f"cannot read the digests: {error}", file=sys.stderr)
        return 2
    export, problems = collect(items, args.by)
    _write(args.out, export)
    proposals = sum(len(case["findings"]) for case in export["cases"])
    exact = sum(1 for case in export["cases"] for src in case["sources"].values() if src["exact"])
    print(f"collected: {len(items)} digest(s), {len(export['cases'])} with a correction, {proposals} proposal(s) ({exact} with an exact target), "
          f"all unlabelled; written to {args.out}")
    for line in problems:
        print(f"  not read: {line}")
    return 0


def label_main(args) -> int:
    if bool(args.group) == bool(args.none):
        print("give one or more --group, or --none", file=sys.stderr)
        return 2
    try:
        with open(args.export, encoding="utf-8") as handle:
            export = json.load(handle)
        groups = [[key.strip() for key in group.split(",") if key.strip()] for group in args.group]
        label(export, args.case, groups, args.by)
    except (OSError, ValueError) as error:
        print(f"cannot label: {error}", file=sys.stderr)
        return 2
    _write(args.export, export)
    print(f"labelled {args.case}: {len(groups)} overlap group(s), by {args.by}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("replay", help="replay the overlap cases and print the counts")
    run.add_argument("fixture")
    take = sub.add_parser("collect", help="the past proposals of saved digests, as a source-linked export")
    take.add_argument("digests", nargs="+", help="JSON files of digest issues as GitHub returns them")
    take.add_argument("-o", "--out", required=True, help="where the export is written")
    take.add_argument("--by", required=True, help="who collects (an agent's or a person's name), kept in the export")
    mark = sub.add_parser("label", help="record a labeller's overlap groups on one case of an export")
    mark.add_argument("export")
    mark.add_argument("--case", required=True, help="the case's id, e.g. control#6444")
    mark.add_argument("--group", action="append", default=[], help="two or more proposal keys, comma-separated; once per group")
    mark.add_argument("--none", action="store_true", help="the labeller found no overlap in this case")
    mark.add_argument("--by", required=True, help="who labels, kept on the case")
    args = parser.parse_args(argv)
    if args.command == "collect":
        return collect_main(args)
    if args.command == "label":
        return label_main(args)
    try:
        cases = load(args.fixture)
    except (OSError, ValueError) as error:
        print(f"cannot read the overlap cases: {error}", file=sys.stderr)
        return 2
    result = replay(cases)
    print(f"overlap cases: {result['cases']} case(s), {result['known']} known overlap(s)")
    for item in result["per_case"]:
        print(f"  {item['id']}: {item['known']} known; before {item['before'][0]} surfaced, {item['before'][1]} wrong pair(s); "
              f"after {item['after'][0]} surfaced, {item['after'][1]} wrong pair(s)" + ("" if item["unchanged"] else "; RECEIPT CHANGED"))
    for side in ("before", "after"):
        print(f"{side}: {result[side][0]} of {result['known']} known overlap(s) surfaced, {result[side][1]} pair(s) on different checks flagged")
    print(f"the rest of every receipt unchanged: {'yes' if result['unchanged'] else 'no'}")
    return 0 if result["unchanged"] and result["after"][1] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
