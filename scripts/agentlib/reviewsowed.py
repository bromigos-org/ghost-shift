"""Are the approvals a commit has enough for this change (docs/forge-main.md,
"How many approvals")?

The lane of the lab's forge asks this of every change that lands on the
reviewers' word (`approval=store`). The store's `approved` says that nobody in
the review's run refused, not that enough approved. So the lane hands on who
approved, by model, and which family wrote the change, and this answers as the
engine does for GitHub (scripts/review.py):

  * one approval by a known model family that did not write it;
  * two, of two such families, where a second review is owed: a path on the
    stricter path, on `review.high_risk_paths` or reserved for every business
    (highrisk.py), a change too long to be listed whole, and one that GPT or
    the lab's model wrote (`work_gpt.merge`, `work_local.merge`).

An answer that does not say who approved or who wrote it, and a model whose
family approvals.py's table does not know, prove nothing: the change waits.
The two approvals of a protected file are proven by approvals.py itself, from
the ledger's whole lines; this comes on top and takes nothing away from it.

It is run from main's own copy, in an interpreter of its own. It is closed,
and so is all it imports."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from . import approvals, controlpaths, globs, highrisk

__all__ = ["owed", "refusal", "main"]

FILES_MOST = 3000              # as scripts/review.py MAX_API_FILES: from here on GitHub's list of a change may be cut short
SECOND = ("", "claude", "gateway")
MERGES = {"gpt": ("work_gpt", ("after_claude", "after_review"), ("on_gate",)), "lab": ("work_local", ("after_claude", "after_review"), ())}


class Unknown(Exception):
    """It cannot be told, so it is a no."""


def _part(data: dict, name: str) -> dict:
    found = data.get(name)
    if found is not None and not isinstance(found, dict):
        raise Unknown(f"`{name}` in business.yml is out of shape")
    return found or {}


def owed(text: str, writer: str, changes: list, control: bool) -> str:
    """Why this change needs a second review, or ''. `text`: business.yml on
    main; `changes`: [[git's status letter, path]], a rename as both its names."""
    import yaml
    try:
        data = yaml.safe_load(text or "")
    except yaml.YAMLError:
        data = None
    if not isinstance(data, dict):
        raise Unknown("business.yml cannot be read")
    review = _part(data, "review")
    paths = [path for _, path in changes]
    if control and any(controlpaths.control_gated(path) or controlpaths.needs_two([path]) for path in paths):
        return "it changes a protected file"
    if writer in MERGES:
        part, two, one = MERGES[writer]
        said = _part(data, part).get("merge", "after_claude")
        if said not in two + one:
            raise Unknown(f"`{part}.merge` in business.yml is out of shape")
        if said in two:
            return f"the {writer} family wrote it"
    second, risky, plain = review.get("second_reviewer", ""), review.get("high_risk_paths"), review.get("second_skips_docs_and_new_tests", False)
    if second not in SECOND or type(plain) is not bool or not isinstance(risky, list) or not all(isinstance(p, str) and globs.valid(p) for p in risky):
        raise Unknown("which files need a second review is not said in business.yml's `review`, or is out of shape")
    if not second:
        return ""
    if len(changes) >= FILES_MOST:
        return f"it changes {FILES_MOST} files or more"
    cfg = SimpleNamespace(review_second_skips_plain=plain, high_risk=lambda path: any(globs.match_any_segment(p, path, ignore_case=True) for p in risky))
    found = highrisk.risky(cfg, paths, highrisk.new_files(changes))
    return f"`{found[0][:200]}` is on a high-risk path" if found else ""


def refusal(ask: dict) -> str:
    """Why these approvals are not enough, or ''."""
    text, writer, given, changes = ask.get("settings"), ask.get("writer"), ask.get("approvals"), ask.get("changes")
    if not isinstance(given, list) or not all(isinstance(a, dict) and isinstance(a.get("engine"), str) and isinstance(a.get("model"), str) and a["model"] for a in given):
        raise Unknown("the store does not say who approved it")
    if writer not in approvals.FAMILIES:
        raise Unknown("the store does not say which model family wrote it")
    if not isinstance(text, str) or not isinstance(changes, list) or not changes \
            or not all(isinstance(c, list) and len(c) == 2 and all(isinstance(x, str) and x for x in c) for c in changes):
        raise Unknown("the question is out of shape")
    why = owed(text, writer, changes, ask.get("control") is True)
    import yaml
    named = _part(yaml.safe_load(text), "review").get("model_families")
    if named is not None and not isinstance(named, dict):
        raise Unknown("`review.model_families` in business.yml is out of shape")
    families = {}
    for approval in given:
        family = approvals.model_family(approval["model"], named or {})
        if family not in approvals.REVIEW_FAMILIES:
            raise Unknown(f"the family of `{approval['model'][:80]}`, which approved it, is not known")
        families[family] = approval["model"]
    others = sorted(set(families) - {writer})
    if not others:
        return f"no model of another family than its writer's ({writer}) approved it"
    if why and len(others) < 2:
        return f"it needs a second review ({why}), and only one other family than its writer's ({writer}) approved it: {others[0]}"
    return ""


def main() -> int:
    """One question on stdin, {settings, writer, approvals, changes, control},
    the answer on stdout as {why}, both JSON."""
    try:
        why = refusal(json.load(sys.stdin))
    except Unknown as unknown:
        why = f"whether its approvals are enough is not known: {unknown}"
    print(json.dumps({"why": why}))
    return 0
