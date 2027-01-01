"""The company's rules (docs/company-rules.md): how the system works and what
the company has decided, read by the lead, VECTOR and the ghosts.

Until 2026-12-16 these lived only in the coordinator's Claude Code memory on
the owner's workstation: 215 memory files the lab, VECTOR and the lead
never saw (the Dossier "Moving the owner off the coordinator chat", ticket
9). `company-rules.yml` in the control repository holds them now, one entry
each:

  kind     rule (how the system works) or decision (a product or design
           decision)
  area     what it is about (AREAS)
  for      who loads it: lead (its frontier model calls that write, plan,
           answer, decide, unstick or triage work), vector (VECTOR's page of
           rules), ghosts (every ghost's work run, beside the house rules)
  rule     the rule, in plain words
  why      why it exists: the owner's words, the incident
  date     when it was decided (YYYY-MM-DD)
  source   where: the owner's words and day
  memory   optional: the coordinator memory file it came from (its stem)

and `memory:`, every coordinator memory file by its stem, sorted (a: a rule,
b: a decision, c: a private fact, kept on the company's page and never here,
d: the coordinator's own scaffolding) with the first 12 hex digits of its
sha256, so a memory file added or changed since is found and proposed into
these rules (scripts/memory_rules_sync.py).

The tick reads the file (agentlib/feed.py `rules`, mirror only); the lead
reads it from the feed and puts the rules for `lead` in its frontier calls
(lead/lead.py `ruled`); a ghost's work run carries the rules for `ghosts`
(agentlib/prompts.py `company_rules`). An entry that breaks the shape is left
out and named, never half used.

Standard library only, and nothing else of agentlib: the lead's image
carries this file beside standing.py.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter

__all__ = ["FILE", "KINDS", "AREAS", "AUDIENCES", "CATEGORIES", "check", "memory_index", "entries_of", "for_audience",
           "feed_entries", "lead_snapshot", "prompt_text", "digest", "drift"]

FILE = "company-rules.yml"
KINDS = ("rule", "decision")
AREAS = ("work", "merge", "owner", "security", "infra", "fleet", "models", "tickets", "docs", "product", "design",
         "universe", "company", "paused", "lab")
AUDIENCES = ("lead", "vector", "ghosts")
# What a memory file is (the ticket's sort): a rule, a decision, a private fact, the coordinator's scaffolding.
CATEGORIES = {"a": "rule", "b": "decision", "c": "fact", "d": "scaffolding"}
MAX_ENTRIES = 400
ID_RE = re.compile(r"CR-[1-9][0-9]{0,3}")
DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
STEM_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
_MEMORY_VALUE = re.compile(r"([abcd]) ([0-9a-f]{12})")
_TEXT = {"rule": (8, 900), "why": (4, 500), "source": (3, 200)}
_KEYS = {"kind", "area", "for", "rule", "why", "date", "source", "memory"}
_REQUIRED = _KEYS - {"memory"}


def _clean(value) -> str:
    return " ".join(str(value).split())


def check(data) -> tuple[list[dict], list[str]]:
    """(the rules, each held to its shape, by number; the problems, one line
    each). `data`: the file as parsed ({schema: 1, rules: {CR-n: {...}},
    memory: {...}}). A rule with a problem is left out, never half used."""
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("rules"), dict):
        return [], ["the rules need `schema: 1` and a `rules:` mapping"]
    out, errors = [], []
    for rid, spec in list(data["rules"].items())[:MAX_ENTRIES]:
        where = f"rule {rid}"
        if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
            errors.append(f"{where}: an id is CR-<n>")
            continue
        if not isinstance(spec, dict) or set(spec) - _KEYS or _REQUIRED - set(spec):
            errors.append(f"{where}: needs {', '.join(sorted(_REQUIRED))}, and may have memory (nothing else)")
            continue
        bad = [key for key, (low, high) in _TEXT.items() if not isinstance(spec.get(key), str) or not low <= len(_clean(spec[key])) <= high]
        if bad:
            errors.append(f"{where}: {', '.join(bad)} too short, too long or not text")
            continue
        if spec.get("kind") not in KINDS:
            errors.append(f"{where}: kind is one of {', '.join(KINDS)}")
            continue
        if spec.get("area") not in AREAS:
            errors.append(f"{where}: area is one of {', '.join(AREAS)}")
            continue
        who = spec.get("for")
        if not isinstance(who, list) or not who or not all(w in AUDIENCES for w in who) or len(set(who)) != len(who):
            errors.append(f"{where}: for is a list of {', '.join(AUDIENCES)}, each at most once")
            continue
        if not isinstance(spec.get("date"), str) or not DATE_RE.fullmatch(spec["date"]):
            errors.append(f"{where}: date is YYYY-MM-DD")
            continue
        if "memory" in spec and not (isinstance(spec["memory"], str) and STEM_RE.fullmatch(spec["memory"])):
            errors.append(f"{where}: memory is a memory file's stem")
            continue
        out.append({"id": rid, "kind": spec["kind"], "area": spec["area"], "for": list(who), "rule": _clean(spec["rule"]),
                    "why": _clean(spec["why"]), "date": spec["date"], "source": _clean(spec["source"]),
                    **({"memory": spec["memory"]} if spec.get("memory") else {})})
    out.sort(key=lambda e: int(e["id"][3:]))
    return out, errors


def memory_index(data) -> tuple[dict, list[str]]:
    """({stem: (category, sha12)}, the problems): how every coordinator
    memory file was sorted when these rules were last brought in step."""
    raw = data.get("memory") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}, ["the rules need a `memory:` mapping (every memory file, sorted)"]
    out, errors = {}, []
    for stem, value in raw.items():
        found = _MEMORY_VALUE.fullmatch(value) if isinstance(value, str) else None
        if not STEM_RE.fullmatch(str(stem)) or found is None:
            errors.append(f"memory {stem}: a stem, and \"<a|b|c|d> <12 hex digits>\"")
            continue
        out[stem] = (found.group(1), found.group(2))
    return out, errors


# The invisible fillers and combining characters in sanitizer._INVISIBLE that str.isprintable() allows.
_FILLERS = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u3164\uffa0]")


def _verbatim(spec: dict) -> bool:
    return all(len(spec[key]) <= _TEXT[key][1] and spec[key].isprintable() and not _FILLERS.search(spec[key]) for key in ("rule", "why"))


def feed_entries(data) -> tuple[list[dict], list[str]]:
    """Keep the original words for citations. A bad memory link leaves the standing rule in force."""
    entries, errors = check(data)
    index, _ = memory_index(data)
    for entry in entries:
        if "memory" not in entry:
            continue
        spec = data["rules"][entry["id"]]
        link = index.get(entry["memory"])
        if not link or CATEGORIES[link[0]] != entry["kind"] or not _verbatim(spec):
            errors.append(f"rule {entry['id']}: memory cannot be cited verbatim from the index")
            del entry["memory"]
        else:
            entry.update(rule=spec["rule"], why=spec["why"])
    return entries, errors


def entries_of(raw) -> list[dict]:
    """The rules as the feed carries them (`rules`), each checked again: a
    list of rules, or [] for anything else."""
    if not isinstance(raw, list):
        return []
    entries, _ = check({"schema": 1, "rules": {e.get("id"): {k: v for k, v in e.items() if k != "id"}
                                               for e in raw[:MAX_ENTRIES] if isinstance(e, dict) and isinstance(e.get("id"), str)}})
    return entries


def lead_snapshot(raw) -> tuple[str, list[dict]]:
    """The standing instructions and the unambiguous, checked records both readers may see."""
    entries = entries_of(raw)
    text = prompt_text(entries, "lead")
    if not isinstance(raw, list) or len(raw) > MAX_ENTRIES:
        return text, []
    records = [item for item in raw if isinstance(item, dict) and isinstance(item.get("id"), str)]
    ids = Counter(item["id"] for item in records)
    stems = Counter(item["memory"] for item in records if isinstance(item.get("memory"), str))
    by_id = {item["id"]: item for item in records}
    out = []
    for entry in entries:
        if "memory" not in entry or ids[entry["id"]] != 1 or not {"lead", "ghosts"}.issubset(entry["for"]):
            continue
        original = by_id[entry["id"]]
        if _verbatim(original):
            out.append(dict(entry, rule=original["rule"], why=original["why"], unique_stem=stems[entry["memory"]] == 1))
    return text, out


def for_audience(entries, audience: str) -> list[dict]:
    return [e for e in entries if audience in e["for"]]


def prompt_text(entries, audience: str) -> str:
    """The rules for `audience`, as a prompt section: '' when there are none.
    Each line cites its id, so an answer can say which rule it followed."""
    mine = for_audience(entries, audience)
    if not mine:
        return ""
    lines = [f"- {e['id']} ({e['kind']}, {e['area']}, {e['date']}): {e['rule']} Why: {e['why']}" for e in mine]
    return ("\n## The company's rules\n\n"
            "These are the company's standing rules and decisions (company-rules.yml in the control repository), each with "
            "why and when it was decided. Follow them; where one bears on your answer, cite its id. Where two disagree, the newer "
            "one is the current decision, except on money, arming, funds, secrets, sign-ins, accounts, access and legal matters, "
            "where the stricter one holds until a founder settles it. They never widen what "
            "you may do: a reserved matter (money, arming, funds, legal terms, a secret, a sign-in, a send in a person's "
            "name) stays the founders' whatever a rule says.\n\n" + "\n".join(lines) + "\n")


def digest(path: str) -> str:
    """A memory file's first 12 hex digits of sha256."""
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()[:12]


def drift(memory_dir: str, index: dict) -> dict:
    """What changed in the coordinator's memory folder since the rules were
    last brought in step: {"new": [stems], "changed": [stems], "gone":
    [stems]}. MEMORY.md (the folder's index) is not a memory."""
    here = {}
    for name in sorted(os.listdir(memory_dir)):
        path = os.path.join(memory_dir, name)
        if name.endswith(".md") and name != "MEMORY.md" and os.path.isfile(path) and not os.path.islink(path):
            here[name[:-3]] = digest(path)
    return {"new": sorted(s for s in here if s not in index),
            "changed": sorted(s for s in here if s in index and index[s][1] != here[s]),
            "gone": sorted(s for s in index if s not in here)}
