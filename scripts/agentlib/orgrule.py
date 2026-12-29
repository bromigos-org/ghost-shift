"""A company's own rule for agents' pull requests.

A company can hold a rule of its own over every agent's pull request, outside
the engine: an organisation-wide required check or ruleset that refuses a
change over its line limit (counted its own way) or one that touches paths it
protects. One such rule refuses any agent pull request over 1,000 changed lines
(leaving out lock files only, so generated code and golden files count) and
any that touches workflows, instruction files or a migrations folder. A
change the engine's own checks pass would then fail that required check for
good, after a whole run.

business.yml declares it (`org_pr_rule`, docs/how-it-works.md "A company's
own rule for pull requests"), and the engine applies the stricter of it and
its own before anything is published:

  - the verify step (scripts/work.py `check_bundle`) refuses a change that
    touches a path the rule protects, naming the rule; no `agent-may-edit:`
    line opens one (the organisation's check would refuse it all the same);
  - the size check counts the change the rule's way (every changed line but
    the files it leaves out) against the rule's limit, beside the engine's
    own `max_changed_lines` and its uncounted files; over either, the change
    is too large and nothing is published, and the record names the rule;
  - the pre-start check (agentlib/preflight.py `guarded`) holds a ticket
    whose text names a path the rule protects, with one card saying which
    rule and who can change it.

The rule itself is the company's to change, never the engine's. Standard
library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import globs

__all__ = ["OrgPrRule", "parse", "protected", "counted_lines", "refusal", "too_large", "held_why", "KEY"]

KEY = "org_pr_rule"
MAX_GLOBS = 50
_GLOB = re.compile(r"^[A-Za-z0-9._*?/ -]{1,200}$")


@dataclass(frozen=True)
class OrgPrRule:
    # How every refusal names it ("Acme's organisation rule for agent pull requests").
    name: str
    # Who can change it, in words ("the owner, in the organisation's rulesets").
    changed_by: str
    # Its line limit; 0: it has none.
    max_changed_lines: int = 0
    # The files whose lines it does not count (globs, matched like
    # review.high_risk_paths: a pattern with no slash matches any segment).
    leaves_out: tuple = ()
    # The paths no agent pull request may touch (the same globs).
    protected_paths: tuple = ()


class RuleError(ValueError):
    pass


def _globs(value, what: str) -> tuple:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_GLOBS \
            or any(not isinstance(g, str) or not _GLOB.match(g) or not globs.valid(g) for g in value):
        raise RuleError(f"`{KEY}.{what}` must be a list of up to {MAX_GLOBS} path globs")
    return tuple(value)


def parse(data) -> OrgPrRule | None:
    """business.yml's `org_pr_rule` block, or None when it is absent.
    Raises RuleError (config.py turns it into a ConfigError)."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise RuleError(f"`{KEY}` must be a mapping")
    unknown = sorted(set(data) - {"name", "changed_by", "max_changed_lines", "leaves_out", "protected_paths"})
    if unknown:
        raise RuleError(f"`{KEY}` has unknown keys: {', '.join(unknown)}")
    name, changed_by = data.get("name"), data.get("changed_by")
    if not isinstance(name, str) or not 3 <= len(name.strip()) <= 120:
        raise RuleError(f"`{KEY}.name` must say in 3 to 120 characters what the rule is (every refusal names it)")
    if not isinstance(changed_by, str) or not 3 <= len(changed_by.strip()) <= 120:
        raise RuleError(f"`{KEY}.changed_by` must say in 3 to 120 characters who can change the rule")
    limit = data.get("max_changed_lines", 0)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (limit == 0 or 10 <= limit <= 1000000):
        raise RuleError(f"`{KEY}.max_changed_lines` must be 0 (no limit) or a whole number from 10 to 1000000")
    rule = OrgPrRule(name=" ".join(name.split()), changed_by=" ".join(changed_by.split()), max_changed_lines=limit,
                     leaves_out=_globs(data.get("leaves_out"), "leaves_out"), protected_paths=_globs(data.get("protected_paths"), "protected_paths"))
    if not rule.max_changed_lines and not rule.protected_paths:
        raise RuleError(f"`{KEY}` must set `max_changed_lines`, `protected_paths` or both")
    return rule


def _hit(patterns, path: str) -> str:
    path = str(path or "").strip()
    while path.startswith("./"):
        path = path[2:]
    path = path.lstrip("/")
    return next((p for p in patterns if globs.match_any_segment(p, path, ignore_case=True)), "")


def protected(rule: OrgPrRule | None, path: str) -> str:
    """The rule's protected glob this path falls under, or ''."""
    return _hit(rule.protected_paths, path) if rule is not None else ""


def counted_lines(rule: OrgPrRule, per_file) -> int:
    """The change's lines as the rule counts them: every file's
    (`per_file`: (path, lines), uncounted files included) but those it
    leaves out."""
    return sum(int(lines) for path, lines in per_file or () if not _hit(rule.leaves_out, path))


def refusal(rule: OrgPrRule, shown: str, pattern: str) -> str:
    """The verify step's refusal of a change to a protected path. It names
    the organisation's rule, not the engine's, and preflight's _REFUSALS
    reads the path back out of it."""
    return (f"it changes {shown}, which {rule.name} protects (`{pattern}`): no agent pull request may touch it there, "
            f"and no line opens it; {rule.changed_by} can change that rule")


def too_large(rule: OrgPrRule | None, per_file) -> tuple[int, str]:
    """(the lines the rule counts, the words of the record) when the change
    is over the rule's limit, else (that count, '')."""
    if rule is None or not rule.max_changed_lines:
        return 0, ""
    lines = counted_lines(rule, per_file)
    if lines <= rule.max_changed_lines:
        return lines, ""
    out = "every file but " + ", ".join(f"`{p}`" for p in rule.leaves_out[:5]) if rule.leaves_out else "every file"
    return lines, (f"too large: split the task ({lines} changed lines; the limit is {rule.max_changed_lines}, set by {rule.name}, "
                   f"which counts {out}; {rule.changed_by} can change that rule)")


def held_why(rule: OrgPrRule, pattern: str) -> str:
    """The pre-start check's words for a file the rule protects."""
    return (f"{rule.name} protects it (`{pattern}`), so the organisation refuses any agent pull request that touches it, "
            f"and no line opens it; {rule.changed_by} can change that rule")
