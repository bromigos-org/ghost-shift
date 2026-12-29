"""The one shape of a ticket the system's models write: a ghost's
`tickets.json` (agentlib/ghosttickets.py), a reviewer's out-of-scope
findings, and the tickets the roadmap planner and the schedules file. One
schema, one checker, here; docs/tickets.md, "The ticket shape", is the same
table for people.

    field       type                 required  limits
    title       one line of text     yes       8 to 120 characters
    why         text                 yes       1 to 1000: what is wrong and why it matters
    acceptance  text                 yes       1 to 500: one check that says it is done ("Done when")
    kind        word                 yes       [a-z][a-z0-9-]{0,30} (fix, test, docs, chore, ci-fix, follow-up, research, ...)
    repo        repository name      yes*      the repository it belongs in (*a reviewer's finding: the one under review)
    size        whole number         yes       1 to 100000 expected changed lines
    evidence    list of citations    yes       1 to 5, each one of: `path:line` or `path:line-line`, an
                                               `https://` URL, `<repo>#<n>`, a tracker ref `ABC-12`;
                                               one string is taken as a list of one
    paths       list of globs        no        at most 20 repository paths or globs the change would touch
    goal        goal id              no        G<n> or O<n>, an id goals.md has (when it loads)
    module      name                 no        at most 80 characters; a module the tracker has
    labels      list of names        no        at most 6, each at most 50 characters; labels the tracker has
    estimate    one of               no        S, M, L, XL (the tracker's scale)
    parent      ref                  no        `ABC-12` or `<repo>#<n>`: the item this is a sub-item of
    blocked_by  list of refs         no        at most 5, each `ABC-12` or `<repo>#<n>`
    due         date                 no        YYYY-MM-DD
    cycle       one of               no        current, next
    assignee    word                 no        a ghost's callsign, a role, or `ghosts` (any ghost): a suggestion
    priority    one of               no        low, medium, high, urgent: a suggestion (agentlib/workorder.py), only with
                                               `priority_why`; high and urgent count as medium
    priority_why one line            no        10 to 200: what makes it so, with the fact behind it

  For the person who decides (docs/ticket-style.md), each plain text; a
  ticket filed without the first four is given them by the rewrite pass
  (agentlib/ticketstyle.py) and refused when it still lacks them:
    what            text             yes**     20 to 600: what this is, in everyday words
    if_accepted     text             yes**     20 to 600: what happens if a person says yes
    if_declined     text             yes**     20 to 600: what happens, or stays, if they say no
    risk            text             yes**     10 to 400: size and risk in everyday words
    risk_level      one of           no        low, medium, high: the risk at a glance (a screen's badge)
    question        one line         no        10 to 200: the one decision, for a decision only the owner makes
    options         list             no        2 to 3 of {"choice": 1 to 80, "leads_to": 1 to 300}
    recommendation  text             no        1 to 300: what we recommend, and why
  For whoever does the work:
    start           text             no        1 to 500: where to start
    not_in_scope    text             no        1 to 500: what this does not do
  (`why`, above, is the person-facing "Why it matters"; "Who raised it" is
  written by the system from its own data, never by a model.)

`check` holds one ticket to its shape: deterministic, nothing a model wrote
is asked to judge another's. `apply_catalog` holds the optional fields to
what the tracker really has (its modules, labels, estimate scale, open
parents, refs, the ghost roster): a value it does not have is dropped with
a note, never invented. The tick does that, with the catalog it fetched.

Standard library only.
"""

from __future__ import annotations

import re

from . import clarity, policy as policies, workorder

__all__ = ["REQUIRED", "OPTIONAL", "PERSON", "DECISION", "WORKER", "TEXT_FIELDS", "FIELDS", "ESTIMATES", "CYCLES", "MAX_EVIDENCE", "check", "apply_catalog", "normal", "goal_ids"]

MIN_TITLE, MAX_TITLE = 8, 120
MAX_WHY = 1000
MAX_ACCEPTANCE = 500
MAX_SIZE = policies.MAX_SIZE
MAX_EVIDENCE = 5
MAX_CITATION = 300
MAX_LABELS = 6
MAX_LABEL = 50
MAX_MODULE = 80
MAX_BLOCKED_BY = 5
ESTIMATES = ("S", "M", "L", "XL")
CYCLES = ("current", "next")

REQUIRED = ("title", "why", "acceptance", "kind", "repo", "size", "evidence")
OPTIONAL = ("paths", "goal", "module", "labels", "estimate", "parent", "blocked_by", "due", "cycle", "assignee")
# The person-facing fields (docs/ticket-style.md): the first four are
# required to file, but a ticket without them is not refused here: the
# rewrite pass writes them (agentlib/ticketstyle.py), and the style check
# refuses one that still lacks them.
PERSON = ("what", "if_accepted", "if_declined", "risk")
DECISION = ("question", "options", "recommendation")
WORKER = ("start", "not_in_scope")
TEXT_FIELDS = PERSON + DECISION + WORKER
RISK_LEVELS = ("low", "medium", "high")
PRIORITY_WHY = (10, 200)
# `priority` without its reason: how soon, only on an alert's ticket, whose words
# are the broker's own (planner.py sends it to the tracker for those alone). One a
# ghost writes without a reason is carried and never sent, nor suggested.
PRIORITIES = ("urgent", "high")
FIELDS = REQUIRED + OPTIONAL + TEXT_FIELDS + ("risk_level", "priority", "priority_why", "rewritten")
TEXT_LIMITS = {"what": (20, 600), "if_accepted": (20, 600), "if_declined": (20, 600), "risk": (10, 400), "question": (10, 200),
               "recommendation": (1, 300), "start": (1, 1500), "not_in_scope": (1, 500)}
MAX_OPTIONS, MAX_CHOICE, MAX_LEADS_TO = 3, 80, 300

_NAME = r"[A-Za-z0-9._-]{1,100}"
_KIND = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRACKER_REF = re.compile(r"^[A-Z0-9]{1,12}-[1-9][0-9]{0,8}$")
_ISSUE_REF = re.compile(rf"^{_NAME}#[1-9][0-9]{{0,8}}$")
_PATH_LINE = re.compile(r"^[A-Za-z0-9._/+-]{1,200}:[1-9][0-9]{0,6}(?:-[1-9][0-9]{0,6})?$")
_URL = re.compile(r"^https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%#?=&+-]{0,250}$")
_GOAL = re.compile(r"^[GO][1-9][0-9]?$")
_DATE = re.compile(r"^(20[0-9]{2})-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
_ASSIGNEE = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")


def _text(value, low: int, high: int, one_line: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not low <= len(value) <= high or _CONTROL.search(value) or (one_line and ("\n" in value or "\r" in value)):
        return None
    return value


def _ref(value) -> bool:
    return isinstance(value, str) and bool(_TRACKER_REF.match(value) or _ISSUE_REF.match(value))


def _citation(value) -> bool:
    return isinstance(value, str) and len(value) <= MAX_CITATION and bool(_PATH_LINE.match(value) or _URL.match(value) or _ref(value))


def _words(value, most: int, each: int) -> list | None:
    if not isinstance(value, list) or len(value) > most or not all(isinstance(v, str) and 1 <= len(v.strip()) <= each and not _CONTROL.search(v) for v in value):
        return None
    out = [v.strip() for v in value]
    return out if len(set(out)) == len(out) else None


def goal_ids(path: str | None = None) -> set | None:
    """The north-star and objective ids of this repository's goals.md (G1,
    O3, ...), or None when it is missing or does not load: then a goal id is
    checked for its shape only."""
    from . import goals
    try:
        found = goals.load(path)
    except (goals.GoalsError, OSError, ValueError):
        return None
    return None if found is None else {item.id for item in [*found.north_star, *found.objectives]}


def normal() -> dict:
    """The optional fields as an item carries them when they are not set
    (the text fields are carried only when set: a line written before them
    reads back the same)."""
    return {"paths": [], "goal": "", "module": "", "labels": [], "estimate": "", "parent": "", "blocked_by": [], "due": "", "cycle": "", "assignee": ""}


def _options(value) -> list | None:
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_OPTIONS:
        return None
    out = []
    for option in value:
        if not isinstance(option, dict) or set(option) != {"choice", "leads_to"}:
            return None
        choice, leads = _text(option["choice"], 1, MAX_CHOICE, one_line=True), _text(option["leads_to"], 1, MAX_LEADS_TO)
        if choice is None or leads is None:
            return None
        out.append({"choice": choice, "leads_to": leads})
    return out if len({o["choice"] for o in out}) == len(out) else None


def check(entry, repo: str = "", goal_ids=None, *, allow_empty_acceptance: bool = False) -> tuple[dict | None, str, list[str]]:
    """(the ticket with every field, or None; why it is refused, or ''; a
    note for each optional field that was left out).

    A missing or malformed required field refuses the ticket; a malformed
    optional field is left out with a note, so a good ticket is not lost for
    one bad extra. `repo`: the repository a reviewer's finding is for (it
    then carries no `repo` of its own). `goal_ids`: the ids goals.md has, or
    None when it does not load (then any well-formed id passes).
    `allow_empty_acceptance` lets planner intake normalize missing or blank
    acceptance to an empty string so it can record those tickets as proposals."""
    if not isinstance(entry, dict):
        return None, "not an object", []
    keys = set(entry) | ({"repo"} if repo else set())
    unknown = sorted(keys - set(FIELDS))
    if unknown:
        return None, f"unknown key(s): {', '.join(unknown)}", []
    if allow_empty_acceptance:
        keys.add("acceptance")
    missing = [key for key in REQUIRED if key not in keys]
    if missing:
        return None, f"missing: {', '.join(missing)}", []
    if repo and "repo" in entry:
        return None, "a finding names no repository: it is for the one under review", []
    title = _text(entry["title"], MIN_TITLE, MAX_TITLE, one_line=True)
    if title is None:
        return None, f"`title` is not one line of {MIN_TITLE} to {MAX_TITLE} characters", []
    why = _text(entry["why"], 1, MAX_WHY)
    acceptance = _text(entry.get("acceptance", ""), 0 if allow_empty_acceptance else 1, MAX_ACCEPTANCE)
    if why is None or acceptance is None:
        return None, f"`why` (at most {MAX_WHY}) and `acceptance` (at most {MAX_ACCEPTANCE}) are plain text", []
    if not isinstance(entry["kind"], str) or not _KIND.match(entry["kind"]):
        return None, "`kind` is one short lowercase word", []
    target = entry.get("repo", repo)
    if not isinstance(target, str) or not re.fullmatch(_NAME, target) or target in (".", ".."):
        return None, "`repo` is a repository name", []
    size = entry["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_SIZE:
        return None, f"`size` is a whole number of changed lines, 1 to {MAX_SIZE}", []
    evidence = entry["evidence"]
    evidence = [evidence] if isinstance(evidence, str) else evidence
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_EVIDENCE or not all(_citation(c) for c in evidence) or len(set(evidence)) != len(evidence):
        return None, f"`evidence` is 1 to {MAX_EVIDENCE} citations: path:line, an https:// URL, <repo>#<n> or a tracker ref", []
    made = {"title": title, "why": why, "acceptance": acceptance, "kind": entry["kind"], "repo": target, "size": size, "evidence": list(evidence), **normal()}
    if allow_empty_acceptance and clarity.missing_done_when(made):
        made["acceptance"] = ""
    notes: list[str] = []

    def optional(key: str, ok, value):
        if ok:
            made[key] = value
        else:
            notes.append(f"`{key}` was left out: {OPTIONAL_WHY[key]}")

    if "paths" in entry:
        paths = entry["paths"]
        optional("paths", isinstance(paths, list) and len(paths) <= policies.MAX_PATHS and len(set(paths)) == len(paths)
                 and all(policies.path_ok(p) for p in paths), list(paths) if isinstance(paths, list) else [])
    if "goal" in entry:
        goal = entry["goal"]
        optional("goal", isinstance(goal, str) and bool(_GOAL.match(goal)) and (goal_ids is None or goal in goal_ids), goal)
    if "module" in entry:
        module = _text(entry["module"], 1, MAX_MODULE, one_line=True)
        optional("module", module is not None, module)
    if "labels" in entry:
        labels = _words(entry["labels"], MAX_LABELS, MAX_LABEL)
        optional("labels", labels is not None, labels)
        for label in [label for label in made["labels"] if workorder.reserved(label)]:
            # "This first" is a person's word and `suggested:...` is code's (agentlib/workorder.py): a filing never says either of itself.
            made["labels"].remove(label)
            notes.append(f"`labels` `{label}` was left out: " + ("only a person says what goes first" if label.casefold() == workorder.FIRST
                                                                    else "suggest one with `priority` and `priority_why`"))
    if "estimate" in entry:
        optional("estimate", entry["estimate"] in ESTIMATES, entry["estimate"])
    if "parent" in entry:
        optional("parent", _ref(entry["parent"]), entry["parent"])
    if "blocked_by" in entry:
        refs = entry["blocked_by"]
        optional("blocked_by", isinstance(refs, list) and len(refs) <= MAX_BLOCKED_BY and all(_ref(r) for r in refs) and len(set(refs)) == len(refs),
                 list(refs) if isinstance(refs, list) else [])
    if "due" in entry:
        optional("due", isinstance(entry["due"], str) and bool(_DATE.match(entry["due"])), entry["due"])
    if "cycle" in entry:
        optional("cycle", entry["cycle"] in CYCLES, entry["cycle"])
    if "assignee" in entry:
        optional("assignee", isinstance(entry["assignee"], str) and bool(_ASSIGNEE.match(entry["assignee"])), entry["assignee"])
    if "risk_level" in entry:
        if entry["risk_level"] in RISK_LEVELS:
            made["risk_level"] = entry["risk_level"]
        else:
            notes.append(f"`risk_level` was left out: one of {', '.join(RISK_LEVELS)}")
    if "priority" in entry:
        # A suggestion, with its reason, and medium at most: a ghost's words alone never make urgent or high.
        reason = _text(entry.get("priority_why"), *PRIORITY_WHY, one_line=True)
        asked, counts = entry["priority"], workorder.capped(entry["priority"])
        if counts and reason:
            made["priority"], made["priority_why"] = counts, reason
            if counts != asked:
                notes.append(f"`priority` {asked} counts as {counts}: only a person, or a severity code read, makes it {asked}")
        elif asked in PRIORITIES and "priority_why" not in entry:
            made["priority"] = asked
        else:
            notes.append(f"`priority` was left out: low, medium, high or urgent, with `priority_why` (one line of {PRIORITY_WHY[0]} to {PRIORITY_WHY[1]} characters)")
    if entry.get("rewritten") is True:
        made["rewritten"] = True          # the rewrite pass wrote its person-facing fields (agentlib/ticketstyle.py)
    for key in TEXT_FIELDS:
        if key not in entry:
            continue
        if key == "options":
            value = _options(entry[key])
        else:
            low, high = TEXT_LIMITS[key]
            value = _text(entry[key], low, high, one_line=(key == "question"))
        if value is None:
            notes.append(f"`{key}` was left out: {OPTIONAL_WHY[key]}")
        else:
            made[key] = value
    return made, "", notes


OPTIONAL_WHY = {
    "paths": f"at most {policies.MAX_PATHS} different repository paths or globs",
    "goal": "a goal id goals.md has (G<n>, O<n>)",
    "module": f"one line of at most {MAX_MODULE} characters",
    "labels": f"at most {MAX_LABELS} different names of at most {MAX_LABEL} characters",
    "estimate": f"one of {', '.join(ESTIMATES)}",
    "parent": "a tracker ref (ABC-12) or <repo>#<n>",
    "blocked_by": f"at most {MAX_BLOCKED_BY} different refs",
    "due": "a date, YYYY-MM-DD",
    "cycle": f"one of {', '.join(CYCLES)}",
    "assignee": "a ghost's callsign, a role, or ghosts",
    **{key: f"plain text of {low} to {high} characters" for key, (low, high) in TEXT_LIMITS.items()},
    "question": f"one line of {TEXT_LIMITS['question'][0]} to {TEXT_LIMITS['question'][1]} characters",
    "options": f"2 to {MAX_OPTIONS} different {{choice, leads_to}}",
}


def apply_catalog(item: dict, catalog: dict | None) -> tuple[dict, list[str]]:
    """The ticket with every optional value the tracker does not have taken
    out, and a note for each: a module, a label, an estimate, a parent or a
    `blocked_by` ref, an assignee it does not know. Nothing is invented or
    corrected. `catalog`: {modules, labels, estimates, refs, roster} as the
    broker describes the tracker (names, refs and callsigns or roles, all
    strings), or None when there is none: then every tracker-only value
    (module, labels, estimate, parent, blocked_by, cycle) goes, since none
    can be checked; a GitHub issue keeps its labels for its own repository."""
    made = dict(item)
    notes: list[str] = []
    catalog = catalog if isinstance(catalog, dict) else None

    def known(key: str) -> set:
        values = (catalog or {}).get(key)
        return {str(v) for v in values} if isinstance(values, (list, tuple, set)) else set()

    def drop(key: str, value, why: str):
        notes.append(f"`{key}` {value!r} was left out: {why}")

    if catalog is None:
        for key in ("module", "estimate", "parent", "cycle"):
            if made[key]:
                drop(key, made[key], "there is no tracker catalog to check it against")
                made[key] = ""
        for key in ("labels", "blocked_by"):
            if made[key]:
                drop(key, made[key], "there is no tracker catalog to check it against")
                made[key] = []
        return made, notes
    if made["module"] and made["module"] not in known("modules"):
        drop("module", made["module"], "the tracker has no such module")
        made["module"] = ""
    labels = known("labels")
    kept = [label for label in made["labels"] if label in labels]
    for label in made["labels"]:
        if label not in labels:
            drop("labels", label, "the tracker has no such label")
    made["labels"] = kept
    if made["estimate"] and made["estimate"] not in (known("estimates") or set(ESTIMATES)):
        drop("estimate", made["estimate"], "not on the tracker's estimate scale")
        made["estimate"] = ""
    # A cycle by when it is (`current`, `next`): only one the tracker has,
    # where the catalog says (agentlib/trackercatalog.py `flat`).
    if made["cycle"] and "cycles" in catalog and made["cycle"] not in known("cycles"):
        drop("cycle", made["cycle"], "the tracker has no such cycle")
        made["cycle"] = ""
    refs = known("refs")
    if made["parent"] and made["parent"] not in refs:
        drop("parent", made["parent"], "no open item has that ref")
        made["parent"] = ""
    blocked = [ref for ref in made["blocked_by"] if ref in refs]
    for ref in made["blocked_by"]:
        if ref not in refs:
            drop("blocked_by", ref, "no open item has that ref")
    made["blocked_by"] = blocked
    if made["assignee"] and made["assignee"] != "ghosts" and made["assignee"] not in known("roster"):
        drop("assignee", made["assignee"], "no ghost or role of that name")
        made["assignee"] = ""
    return made, notes
