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
Until Thursday, 31 December 2026, 16:00 Pacific, one or two approvals by GPT
are enough for the files controlpaths.py lists for it (`gpt_alone`), and only
where approvals.py proves them: a protected file of the control repository.
What the store says here names neither the rule an approval was given under
nor every family that wrote the change, so any other change waits.

The two approvals of a protected file are proven by approvals.py itself, from
the ledger's whole lines; this comes on top and takes nothing away from it.

It is run from main's own copy, in an interpreter of its own. It is closed,
and so is all it imports."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from . import approvals, controlpaths, globs, highrisk
try:
    from . import gptaloneorg  # noqa: F401  the lane takes from main what is loaded here, and `controlpaths.gpt_alone_org` asks it
except Exception:
    pass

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
    found = _risky(review, changes)
    return f"`{found[0][:200]}` is on a high-risk path" if found else ""


def _risky(review: dict, changes: list) -> list:
    """The changed files on a high-risk path, by the settings `owed` found in shape."""
    risky = review.get("high_risk_paths") or []
    cfg = SimpleNamespace(review_second_skips_plain=review.get("second_skips_docs_and_new_tests", False),
                          high_risk=lambda path: any(globs.match_any_segment(p, path, ignore_case=True) for p in risky))
    return highrisk.risky(cfg, [path for _, path in changes], highrisk.new_files(changes))


def alone(text: str, writer: str, changes: list, control: bool) -> int:
    """How many approvals by GPT are enough for this change today, or 0 (controlpaths.py `gpt_alone`): asked of every file that
    is protected or on a high-risk path. A change too long to be listed whole is as strict as ever, and so is one approvals.py
    does not ask two approvals of: only its proof says that they were given under the rule, and that GPT wrote none of it."""
    import yaml
    data = yaml.safe_load(text)
    if len(changes) >= FILES_MOST or not control or not controlpaths.needs_two([path for _, path in changes]):
        return 0
    files = controlpaths.gpt_alone_files([path for _, path in changes], control, _risky(_part(data, "review"), changes))
    return controlpaths.gpt_alone(data.get("org") or "", control, files, {writer})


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
    if why and others == ["gpt"]:
        # The gate's approval and a second one asked afresh are two lines' worth of one run (sessions/verdicts.py `_approvals`).
        enough = alone(text, writer, changes, ask.get("control") is True)
        asked = {approval["engine"] for approval in given if approvals.model_family(approval["model"], named or {}) == "gpt"} & {"gate", "second"}
        if enough and len(asked) >= enough:
            return ""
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
