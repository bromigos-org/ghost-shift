#!/usr/bin/env python3
"""The schema of a shift-doctor proposal export, and its check (ticket 4405,
control#6449; docs/shift-doctor.md, "Past proposals, labelled").

`scripts/doctor_overlaps.py collect` writes the export and `label` records
its overlap groups; `replay` reads it. This holds an export to one written
shape before it is replayed or handed on:

  * SCHEMA (JSON Schema, draft 2020-12) names every field an export may
    have, and refuses any other: each case's overlap labels
    (`known_overlaps`, `labelled`, and who labelled it and when) and each
    proposal's source reference (the digest's address and the proposal's
    line in `sources`). A proposal carries only the fields `collect` rebuilds
    from a receipt, so a field that could hold more (a ticket's body, a
    finding's facts) has no place in it.
  * What the schema cannot say: every proposal has exactly one source and
    each source is in the case's own digest, a key is in one case once, an
    overlap group names the case's own proposals and no proposal twice, and
    with `--labelled` every case is labelled (what `replay` needs).
  * Nothing sensitive, in any key or value: a credential shape the engine
    redacts (`agentlib/scrub.py`, the same list the live transcript is
    cleaned with) or customer data (an email address, a phone number). The
    place is named; the value never printed.

    python3 scripts/doctor_export_check.py export.json [--labelled]

Exit 0 when the export holds, 1 with one line per problem, 2 for a file it
cannot read. No network, standard library only: SCHEMA is read by
`schema_errors`, which knows exactly the keywords SCHEMA uses and refuses
any other, so any JSON Schema tool reads the same schema the same way.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import controlpaths, scrub  # noqa: E402
from doctor_overlaps import CORRECTIONS, EXPORT_FORMAT as FORMAT  # noqa: E402  (the producer's own names)
_WHEN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
_ISSUE = r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*$"
_NAME = {"type": "string", "minLength": 1, "maxLength": 200}
_TEXT = {"type": "string", "maxLength": 2000}

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Shift-doctor proposal export",
    "type": "object",
    "additionalProperties": False,
    "required": ["format", "about", "collected_by", "collected_at", "digests_read", "cases"],
    "properties": {
        "format": {"const": FORMAT},
        "about": _TEXT,
        "collected_by": _NAME,
        "collected_at": {"type": "string", "pattern": _WHEN},
        "digests_read": {"type": "integer", "minimum": 0},
        "cases": {"type": "array", "items": {"$ref": "#/$defs/case"}},
    },
    "$defs": {
        "case": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "source", "mode", "findings", "sources", "known_overlaps", "labelled"],
            "properties": {
                "id": {"type": "string", "pattern": r"^[A-Za-z0-9_.-]+#[1-9][0-9]*$"},
                "source": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["url", "created_at", "findings_said", "findings_read"],
                    "properties": {
                        "url": {"type": "string", "pattern": _ISSUE},
                        "created_at": {"anyOf": [{"const": ""}, {"type": "string", "pattern": _WHEN}]},
                        "findings_said": {"type": "integer", "minimum": 0},
                        "findings_read": {"type": "integer", "minimum": 0},
                    },
                },
                "mode": {"type": "string", "pattern": "^[a-z_]+$"},
                "findings": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/proposal"}},
                # The source reference of each proposal, by its key.
                "sources": {"type": "object", "additionalProperties": {"$ref": "#/$defs/source"}},
                # The overlap labels: groups of two or more proposal keys a labeller found to act on the same check.
                "known_overlaps": {"type": "array", "items": {"type": "array", "minItems": 2, "uniqueItems": True, "items": _NAME}},
                "labelled": {"type": "boolean"},
                "labelled_by": _NAME,
                "labelled_at": {"type": "string", "pattern": _WHEN},
            },
            "if": {"properties": {"labelled": {"const": True}}},
            "then": {"required": ["labelled_by", "labelled_at"]},
            "else": {"properties": {"known_overlaps": {"maxItems": 0}}, "not": {"anyOf": [{"required": ["labelled_by"]}, {"required": ["labelled_at"]}]}},
        },
        "proposal": {
            "type": "object",
            "additionalProperties": False,
            "required": ["key", "check", "severity", "title", "summary", "evidence", "action", "repo"],
            "properties": {
                "key": {"type": "string", "pattern": r"^[a-z0-9_]+:[1-9][0-9]*:[1-9][0-9]*$"},
                "check": {"type": "string", "pattern": "^[a-z0-9_]+$"},
                "severity": {"enum": ["block", "slow", "info"]},
                "title": _TEXT,
                "summary": _TEXT,
                "evidence": {"type": "array", "items": _TEXT},
                "action": {"enum": list(CORRECTIONS)},
                "repo": {"type": "string", "pattern": r"^[A-Za-z0-9_.-]*$"},
                "rerun": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["repo", "run_id"],
                    "properties": {"repo": {"type": "string", "pattern": r"^[A-Za-z0-9_.-]+$"},
                                   "run_id": {"type": "integer", "minimum": 1},
                                   "cancel": {"const": True}},
                },
                "rearm": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["path"],
                    "properties": {"path": {"type": "string", "pattern": r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*\.ya?ml$"}},
                },
            },
        },
        "source": {
            "type": "object",
            "additionalProperties": False,
            "required": ["url", "line", "exact"],
            "properties": {
                "url": {"type": "string", "pattern": _ISSUE},
                "line": {"type": "integer", "minimum": 1},
                "exact": {"type": "boolean"},
                "why_not_exact": _TEXT,
            },
            "if": {"properties": {"exact": {"const": False}}},
            "then": {"required": ["why_not_exact"]},
            "else": {"not": {"required": ["why_not_exact"]}},
        },
    },
}

# Customer data a proposal has no reason to hold. A digest names repositories, runs, checks and workflows, never a person.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\w/.-])(?:\+[1-9][0-9]{0,2}[ .-]?)?\(?[0-9]{3}\)?[ .-][0-9]{3}[ .-][0-9]{4}(?![\w/-])")


def _masked(text: str) -> str:
    return PHONE.sub("[PHONE]", EMAIL.sub("[EMAIL]", scrub.scrub(text)))


def _place(path: list) -> str:
    """Where in the document, with a key that is itself sensitive masked."""
    return "".join(f"[{p}]" if isinstance(p, int) else f".{_masked(str(p))}" for p in path) or "(top)"


def _strings(value, path: list):
    """Every string of the document, keys included, with where it is."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield path + [key], str(key)
            yield from _strings(item, path + [key])
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, path + [index])


def sensitive(document) -> list[str]:
    """Where the document holds a credential shape or customer data; the value is never repeated."""
    out = []
    for path, text in _strings(document, []):
        if scrub.scrub(text) != text:
            out.append(f"{_place(path)}: holds a credential shape")
        if EMAIL.search(text):
            out.append(f"{_place(path)}: holds an email address")
        if PHONE.search(text):
            out.append(f"{_place(path)}: holds a phone number")
    return out


def _consistency(export: dict, labelled: bool) -> list[str]:
    out, seen_keys = [], set()
    for case in export["cases"]:
        cid = case["id"]
        keys = [f["key"] for f in case["findings"]]
        for key in sorted({k for k in keys if keys.count(k) > 1} | (set(keys) & seen_keys)):
            out.append(f"case {cid}: the key {key} is not unique")
        seen_keys |= set(keys)
        number = cid.rsplit("#", 1)[1]
        for key in keys:
            if key.split(":")[1] != number:
                out.append(f"case {cid}: the key {key} names another digest")
        for key in sorted(set(keys) - set(case["sources"])):
            out.append(f"case {cid}: the proposal {key} has no source reference")
        for key in sorted(set(case["sources"]) - set(keys)):
            out.append(f"case {cid}: a source reference for {key}, which is no proposal of it")
        if not case["source"]["url"].endswith(f"/issues/{number}"):
            out.append(f"case {cid}: its source is another issue")
        for key, source in sorted(case["sources"].items()):
            if source["url"] != case["source"]["url"]:
                out.append(f"case {cid}: the source of {key} is not the case's digest")
        for item in case["findings"]:
            if "rearm" in item and not controlpaths.workflow_file(item["rearm"]["path"]):
                out.append(f"case {cid}: {item['key']} rearms a file that is no workflow")
        if case["source"]["findings_read"] > case["source"]["findings_said"]:
            out.append(f"case {cid}: more findings read than its receipt says")
        grouped: set = set()
        for group in case["known_overlaps"]:
            for key in sorted(set(group) - set(keys)):
                out.append(f"case {cid}: an overlap label names {key}, which is no proposal of it")
            for key in sorted(grouped & set(group)):
                out.append(f"case {cid}: {key} is in two overlap labels")
            grouped |= set(group)
        if labelled and not case["labelled"]:
            out.append(f"case {cid}: not labelled yet, so the replay refuses it")
    return out


# --------------------------------------------------------------- the schema's reader
# The keywords SCHEMA uses, read with JSON Schema's meaning (draft 2020-12) and jsonschema's wording. Standard library
# only, so the check runs wherever doctor_overlaps.py runs: the authorized agent's shell and the tests job before the
# gate have no jsonschema. A keyword SCHEMA starts to use and this reader does not know raises, never passes
# (KEYWORDS); tests/test_doctor_export_check.py holds the reader to jsonschema's verdicts where that is installed.

KEYWORDS = {"$schema", "$defs", "$ref", "title", "type", "const", "enum", "pattern", "minLength", "maxLength", "minimum",
            "minItems", "maxItems", "uniqueItems", "required", "properties", "additionalProperties", "items",
            "if", "then", "else", "not", "anyOf"}
_TYPES = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list), "string": lambda v: isinstance(v, str),
          "boolean": lambda v: isinstance(v, bool), "integer": lambda v: isinstance(v, int) and not isinstance(v, bool)}


def _equal(a, b) -> bool:
    """JSON's equality: true is not 1."""
    return type(a) is type(b) and a == b if isinstance(a, bool) or isinstance(b, bool) else a == b


def schema_errors(value, schema: dict, path: list | None = None, root: dict | None = None) -> list[tuple[list, str]]:
    """(where, why) for each way `value` breaks `schema`; [] when it holds."""
    path, root = path or [], root or schema
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise ValueError(f"the schema uses {', '.join(sorted(unknown))}, which this reader does not know")
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        return schema_errors(value, target, path, root)
    out: list[tuple[list, str]] = []
    if "type" in schema and not _TYPES[schema["type"]](value):
        return [(path, f"{value!r} is not of type {schema['type']!r}")]
    if "const" in schema and not _equal(value, schema["const"]):
        out.append((path, f"{schema['const']!r} was expected"))
    if "enum" in schema and not any(_equal(value, option) for option in schema["enum"]):
        out.append((path, f"{value!r} is not one of {schema['enum']!r}"))
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append((path, f"{value!r} does not match {schema['pattern']!r}"))
        if len(value) < schema.get("minLength", 0):
            out.append((path, f"{value!r} should be non-empty" if schema["minLength"] == 1 else f"{value!r} is too short"))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append((path, f"{value!r} is too long"))
    if isinstance(value, int) and not isinstance(value, bool) and "minimum" in schema and value < schema["minimum"]:
        out.append((path, f"{value!r} is less than the minimum of {schema['minimum']!r}"))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append((path, f"{value!r} should be non-empty" if schema["minItems"] == 1 else f"{value!r} is too short"))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append((path, f"{value!r} should be empty" if schema["maxItems"] == 0 else f"{value!r} is too long"))
        if schema.get("uniqueItems") and any(_equal(a, b) for a, b in itertools.combinations(value, 2)):
            out.append((path, f"{value!r} has non-unique elements"))
        if "items" in schema:
            for index, item in enumerate(value):
                out += schema_errors(item, schema["items"], path + [index], root)
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                out.append((path, f"{name!r} is a required property"))
        known = schema.get("properties", {})
        for name, item in value.items():
            if name in known:
                out += schema_errors(item, known[name], path + [name], root)
        extra = schema.get("additionalProperties", True)
        others = [name for name in value if name not in known]
        if extra is False and others:
            listed = ", ".join(repr(name) for name in others)
            out.append((path, f"Additional properties are not allowed ({listed} {'was' if len(others) == 1 else 'were'} unexpected)"))
        elif isinstance(extra, dict):
            for name in others:
                out += schema_errors(value[name], extra, path + [name], root)
    if "if" in schema:
        branch = schema.get("then") if not schema_errors(value, schema["if"], path, root) else schema.get("else")
        if branch is not None:
            out += schema_errors(value, branch, path, root)
    if "not" in schema and not schema_errors(value, schema["not"], path, root):
        out.append((path, f"{value!r} should not be valid under {schema['not']!r}"))
    if "anyOf" in schema and all(schema_errors(value, option, path, root) for option in schema["anyOf"]):
        out.append((path, f"{value!r} is not valid under any of the given schemas"))
    return out


def check(document, labelled: bool = False) -> list[str]:
    """Every problem of an export, one line each; [] when it holds."""
    problems = [f"{_place(where)}: {why}" for where, why in schema_errors(document, SCHEMA)]
    if not problems:
        problems = _consistency(document, labelled)
    # A message may quote a key or a value: what the sensitive scan finds is masked in every line, never repeated.
    return [_masked(line) for line in problems] + sensitive(document)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("export", help="a shift-doctor proposal export (doctor_overlaps.py collect)")
    parser.add_argument("--labelled", action="store_true", help="every case must be labelled, as the replay needs")
    args = parser.parse_args(argv)
    try:
        with open(args.export, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"cannot read the export: {error}", file=sys.stderr)
        return 2
    problems = check(document, args.labelled)
    if problems:
        print(f"the export does not hold: {len(problems)} problem(s)")
        for line in problems:
            print(f"  {line}")
        return 1
    cases = document["cases"]
    print(f"the export holds: {len(cases)} case(s), {sum(len(c['findings']) for c in cases)} proposal(s), "
          f"{sum(1 for c in cases if c['labelled'])} labelled, nothing sensitive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
