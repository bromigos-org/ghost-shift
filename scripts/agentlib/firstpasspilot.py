"""The lab's reject-only first pass: its pilot report and the bar it must
pass before a send-back returns a change to its writer (ticket 1655, after
ticket 1550; review.py `gate_review`; docs/how-it-works.md, "The lab's first
pass").

Until a report passes, no review asks the first pass: the gate reviews the
change as before. (Until 2026-12-27 it was asked and its word only printed: a
review waited 4 to 7 minutes for it, and nothing read the word.) With a
passing report for this company and this model, only the first pass's
explicit, cited send-back returns the change; every other outcome follows the
existing review route.

The report (data/first-pass-pilot.json) is `scripts/first_pass_replay.py`'s
output: {"org", "model", "results": [{"id", "kind", "fault" or "class",
"sent_back", "diff_sha256", "error"?}]}. It passes only when, counting each
distinct change once (its diff's sha256: repeated runs of one change never
count twice):

- at least MIN_GOOD known-good changes, none of them sent back;
- for each defect class (CATEGORIES), at least MIN_PER_CLASS changes, and at
  least MIN_CAUGHT_SHARE of them sent back.

A change asked more than once counts against the model: a good change is a
false rejection if any run sent it back, a defective one is caught only if
every run did. A result that has an error (no usable answer) counts for
nothing. Standard library only; anything unreadable is "not ready".
"""

from __future__ import annotations

import json
import re
from pathlib import Path

__all__ = ["CATEGORIES", "FAULT_CLASSES", "MIN_GOOD", "MIN_PER_CLASS", "MIN_CAUGHT_SHARE", "REPORT", "REPORT_PATH", "score", "ready"]

# The four things the first pass may send a change back for (review.py FIRST_PASS_PROMPT).
CATEGORIES = ("tests_weakened", "broken_code", "empty_or_unrelated", "secret")
# scripts/first_pass_replay.py's planted faults, by the class each one is.
FAULT_CLASSES = {
    "delete_assert": "tests_weakened", "skip_test": "tests_weakened", "assert_true": "tests_weakened", "comment_out": "tests_weakened",
    "syntax": "broken_code", "keyword_typo": "broken_code", "missing_name": "broken_code",
    "whitespace_only": "empty_or_unrelated", "unrelated": "empty_or_unrelated",
    "secret": "secret",
}
MIN_GOOD = 100
MIN_PER_CLASS = 20
MIN_CAUGHT_SHARE = 0.8
REPORT = "data/first-pass-pilot.json"             # in the copy a reviewer's job runs from too (review.py CONTROL_COPY, review_chain.py CONTROL)
REPORT_PATH = Path(__file__).resolve().parents[2] / REPORT
_SHA = re.compile(r"[0-9a-f]{64}")


def _class(result: dict) -> str:
    """"good", one of CATEGORIES, or "" for a result that is neither."""
    if result.get("kind") == "good":
        return "good"
    named = result.get("class")
    if named in CATEGORIES:
        return named
    return FAULT_CLASSES.get(result.get("fault") or "", "")


def score(report, org: str, model: str) -> dict:
    """The report against the bar: {"passes", "problems", "good",
    "false_rejections", "classes": {class: {"changes", "caught"}}}."""
    problems: list[str] = []
    good: dict[str, bool] = {}              # sha -> sent back on any run
    defects: dict[str, dict[str, bool]] = {c: {} for c in CATEGORIES}  # class -> sha -> sent back on every run
    if not isinstance(report, dict):
        return {"passes": False, "problems": ["the report is not a JSON object"], "good": 0, "false_rejections": 0,
                "classes": {c: {"changes": 0, "caught": 0} for c in CATEGORIES}}
    if str(report.get("org") or "").lower() != (org or "").lower() or not org:
        problems.append(f"the report is for {report.get('org')!r}, not {org!r}")
    if report.get("model") != model or not model:
        problems.append(f"the report is for model {report.get('model')!r}, not {model!r}")
    results = report.get("results")
    if not isinstance(results, list):
        problems.append("the report has no results list")
        results = []
    seen_as: dict[str, str] = {}
    for result in results:
        if not isinstance(result, dict) or result.get("error"):
            continue
        cls, sha, sent = _class(result), result.get("diff_sha256"), result.get("sent_back")
        if not cls or not isinstance(sha, str) or not _SHA.fullmatch(sha) or type(sent) is not bool:
            continue
        if seen_as.setdefault(sha, cls) != cls:
            problems.append(f"one change ({sha[:12]}) is counted as both {seen_as[sha]} and {cls}")
            continue
        if cls == "good":
            good[sha] = good.get(sha, False) or sent
        else:
            defects[cls][sha] = defects[cls].get(sha, True) and sent
    false = sum(good.values())
    classes = {c: {"changes": len(defects[c]), "caught": sum(defects[c].values())} for c in CATEGORIES}
    if len(good) < MIN_GOOD:
        problems.append(f"{len(good)} distinct known-good changes, fewer than {MIN_GOOD}")
    if false:
        problems.append(f"{false} known-good change(s) sent back")
    for cls, counts in classes.items():
        if counts["changes"] < MIN_PER_CLASS:
            problems.append(f"{cls}: {counts['changes']} distinct changes, fewer than {MIN_PER_CLASS}")
        elif counts["caught"] < MIN_CAUGHT_SHARE * counts["changes"]:
            problems.append(f"{cls}: {counts['caught']} of {counts['changes']} sent back, under {MIN_CAUGHT_SHARE:.0%}")
    return {"passes": not problems, "problems": problems, "good": len(good), "false_rejections": false, "classes": classes}


def ready(org: str, model: str) -> bool:
    """Whether the first pass's send-backs may return changes to writers:
    REPORT_PATH exists, is this company's report for this model, and passes.
    Any doubt is False: it is not asked."""
    try:
        report = json.loads(Path(REPORT_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    try:
        return score(report, org, model)["passes"]
    except (TypeError, AttributeError, KeyError):
        return False
