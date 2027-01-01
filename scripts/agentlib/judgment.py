"""Did a move of the default branch change how a change is judged, or only the
code around it? (docs/how-it-works.md, "An approval across a moved base")

An approval is for a change judged by the rules of its day. The planner's
REVIEW_CONTRACT names the files that hold those rules, and until 2026-12-23
any change of one of them voided every earlier approval: ten changes in two
days that moved ledger lines and time limits, and 18 approved changes that
waited for a fresh review.

agentlib/judgment.yml says it instead, for the six of those files that are
code. Each text a file has had there is one line, by git's own id of that
text, with one word for what it did to the judging: `same`, `anew`, or
`asked:<check>`, a new rule plain code can decide for one change (CHECKS). An
approval stands when no line between the text at its base and the one on the
default branch now is `anew`, and each check those lines name passes now, by
the default branch's code, for exactly the commit it is for.

- The base says nothing about itself: only the text it had is looked up, in
  the list as the default branch has it now.
- The prompts and review-rules.yml are what is asked. They have no list, so a
  change of one always voids.
- A text that isn't listed, a list that can't be read or says something odd,
  a check nobody knows or that can't be told: voided. tests/test_judgment.py
  keeps the newest text listed.
- A check is asked too when the move changed the file that decides it
  (DECIDED_BY), with or without a line.
"""

from __future__ import annotations

import re

from . import approvals, controlpaths, highrisk, miniyaml, sanitizer

__all__ = ["PATH", "FILES", "CHECKS", "DECIDED_BY", "NotSaid", "history", "between", "texts", "moved", "judges", "second_review", "third_company", "link_password"]

PATH = "scripts/agentlib/judgment.yml"
# {the list's name in judgment.yml: the file}. The rest of planner.REVIEW_CONTRACT has no list.
FILES = {name.rsplit("/", 1)[1]: name for name in (
    ".github/workflows/review.yml", "scripts/review.py", "scripts/agentlib/verdict.py", "scripts/agentlib/reviewcap.py",
    "scripts/agentlib/addressed.py", "scripts/agentlib/visionjudge.py")}
# The rules an earlier approval is held to again, in the order they are asked (planner `asked_again`).
CHECKS = ("second-review", "third-company", "link-password")
# The files outside the contract that decide one of them: moved, it is asked, whatever judgment.yml says.
DECIDED_BY = {"scripts/agentlib/highrisk.py": "second-review", "scripts/agentlib/sanitizer.py": "link-password", "scripts/agentlib/linkpasswords.py": "link-password"}
_LINE = re.compile(r"([0-9a-f]{40}) (anew|same|asked:[a-z-]{1,40}) ([#A-Za-z0-9-]{2,40}): (\S.{14,400})")
_ENTRY = re.compile(r"100(?:644|755) blob ([0-9a-f]{40})\t(.+)", re.DOTALL)


class NotSaid(ValueError):
    """judgment.yml does not say it in the one form that counts."""


def history(text: str | None) -> dict:
    """{file: [(the text's id, its word, which change, why), ...]}, oldest first. NotSaid for anything else."""
    try:
        data = miniyaml.loads(text or "")
    except miniyaml.YamlError as error:
        raise NotSaid(f"it does not parse: {error}") from None
    if not isinstance(data, dict) or set(data) != set(FILES):
        raise NotSaid(f"it must have exactly these lists: {', '.join(FILES)}")
    out = {}
    for name, path in FILES.items():
        lines = data[name] if isinstance(data[name], list) else []
        found = [_LINE.fullmatch(line) if isinstance(line, str) else None for line in lines]
        if not found or None in found:
            raise NotSaid(f"{name}: each line is \"<the text's id> anew|same|asked:<check> <the change>: <why>\"")
        out[path] = [match.groups() for match in found]
    return out


def between(lines: list, old: str | None, new: str | None) -> list | None:
    """The words of the lines after the text `old`, up to the text `new`; None when either is not listed. A text listed
    twice (a file put back) is taken where most lines lie between."""
    ids = [line[0] for line in lines]
    if old not in ids or new not in ids:
        return None
    first, last = ids.index(old), len(ids) - 1 - ids[::-1].index(new)
    return [line[1] for line in lines[min(first, last) + 1:max(first, last) + 1]]


def texts(listing: str | None) -> dict:
    """{file: the id of its text} from git's `ls-tree -z`, plain files only; {} when it could not be read."""
    found = [_ENTRY.fullmatch(entry) for entry in (listing or "").split("\0")]
    return {match.group(2): match.group(1) for match in found if match}


def moved(paths, base: dict, now: dict, said: str | None) -> tuple[str, str, set]:
    """(the first of these files whose text may judge differently `now` than at the approval's `base`, why, set()), or
    ('', '', the checks to ask) when each judges as before but for those. `base`, `now`: `texts` of the two commits; `said`:
    judgment.yml as the default branch has it now."""
    for path in paths:
        if path not in FILES.values():
            return path, "a change of this file always changes how a change is judged", set()
    try:
        known = history(said)
    except NotSaid as error:
        return (paths[0], f"judgment.yml does not say that it judges as before: {error}", set()) if paths else ("", "", set())
    asked = set()
    for path in paths:
        words = between(known[path], base.get(path), now.get(path))
        if words is None:
            return path, "judgment.yml does not list both its text now and the one it was judged by", set()
        for word in words:
            check = word.partition(":")[2]
            if word != "same" and check not in CHECKS:
                return path, "a change is judged differently since", set()
            asked |= {check} - {""}
    return "", "", asked


# -- the checks: why an earlier approval does not pass this rule of today, or '' ---------------------------------------

def judges(entry, families: dict | None = None) -> tuple:
    """The model families whose approval this ledger line is: the gate's, or the second reviewer's with the gate's it names."""
    models = [entry.model, entry.gate_model] if entry.engine == "second" else [entry.model]
    if entry.engine == "second" and not entry.gate_model:
        models = [entry.model or "claude"]      # our own accounts' Claude, which older lines do not name
    return tuple(approvals.model_family(model, families or {}) for model in models)


def second_review(cfg, files: list, approved_by, writer: str, two: str, alone: bool = False) -> str:
    """Does the change need a second reviewer by highrisk.py as it is now, and has it no such approval? `files`: every
    (GitHub's status, path), a rename as both names; `approved_by`: the families that approved it; `writer`: the family that wrote last;
    `two`: why its approvals are not the two a protected file takes (approvals.py `pair`), or ''; `alone`: approvals by GPT can be
    enough for these files today (controlpaths.py `gpt_alone`), and `two` says whether they are."""
    paths = [path for _status, path in files]
    protected = next((path for path in paths if controlpaths.shut(path) or controlpaths.guarded_entry(path)), "")
    if protected and two:
        return f"it changes a protected file, `{protected[:200]}`, and {two}"
    risky = highrisk.risky(cfg, paths, highrisk.new_files(files)) if cfg.review_second else []
    if not risky or alone and not two:
        return ""
    if writer not in approvals.FAMILIES:
        return "the ledger does not say which company's model wrote it"
    others = {family for family in approved_by if family in approvals.REVIEW_FAMILIES} - {writer}
    return "" if len(others) > 1 else f"it needs a second reviewer today (`{risky[0][:200]}`), and has no such approval"


def third_company(wrote, approved_by) -> str:
    """Did two companies' models write it, and one of them judge it? `wrote`: every family that ever wrote for its ticket."""
    wrote = set(wrote)
    if not wrote or not wrote <= set(approvals.FAMILIES):
        return "the ledger does not say which companies' models wrote it"
    if len(wrote) == 1:
        return ""
    named = " and ".join(sorted(wrote))
    if not approved_by or not set(approved_by) <= set(approvals.REVIEW_FAMILIES):
        return f"{named} wrote it, and the ledger does not say whose model judged it"
    own = sorted(wrote & set(approved_by))
    return f"{named} wrote it, and {own[0]} judged it" if own else ""


def link_password(diff: str) -> str:
    """Does the change add what sanitizer.py refuses now, a link with its password written out among it?"""
    return "it adds a credential-shaped string" + sanitizer.written_out_logins(diff) if sanitizer.diff_secrets(diff)[0] else ""
