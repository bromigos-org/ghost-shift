"""Authenticated acceptance narrowing, separate from permission to edit files."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from . import markers, runtime, starts, unstick
from .github import ACTIONS_BOT

FILE = "effective-scope.txt"
_PUBLISHED = re.compile(r"\A<!-- agent-effective-scope repo=([A-Za-z0-9._-]{1,100}) issue=([1-9][0-9]{0,8}) head=([0-9a-f]{40}) task=([0-9a-f]{32}) epoch=([0-9]{8}T[0-9]{6}Z) digest=([0-9a-f]{64}) run=([0-9]{1,15}) -->\Z")
_HELD = re.compile(r"^<!-- agent-scope-hold repo=([A-Za-z0-9._-]{1,100}) issue=([1-9][0-9]{0,8}) task=([0-9a-f]{32}) epoch=([0-9]{8}T[0-9]{6}Z) head=([0-9a-f]{40}) base=([0-9a-f]{40}) archive=([0-9a-f]{64}) run=([0-9]{1,15}) -->$", re.M)


class ScopeError(Exception):
    """The attempt's acceptance scope cannot be established unchanged."""


@dataclass(frozen=True, slots=True)
class Scope:
    digest: str
    why: str = ""
    done_when: str = ""
    reconciliation: str = ""
    review_since: str = ""

    def body(self, original: str) -> str:
        if not self.done_when:
            return original
        return ("The authenticated lead decision narrows this ticket's acceptance. "
                "It grants no permission to change files.\n\n"
                f"Reason: {self.why}\nDone when: {self.done_when}\n\n"
                "Original issue, retained as provenance; its superseded scope is not required:\n" + original)


def _decisions(gh, cfg, repo: str, issue: int) -> list:
    comments = runtime.ledger_comments(gh, cfg, unstick.TITLE, months=6, direct=True, strict=True)
    unchanged = [comment for comment in comments if not comment.get("updated_at")
                 or comment.get("updated_at") == comment.get("created_at")]
    found = [line for line in unstick.lines(unchanged, ACTIONS_BOT)
             if line["repo"] == repo and line["issue"] == int(issue)
             and line["where"] == "issue"]
    if not found:
        return []
    branch = gh.repo(cfg.org, cfg.control_repo).get("default_branch") or "main"
    return [line for line in found if starts.checked_run(
        gh, cfg.org, cfg.control_repo, line["run"], gh.workflow_run(cfg.org, cfg.control_repo, line["run"]),
        (starts.TICK,), branch, at=line["at"])]


def has_narrowing(gh, cfg, repo: str, issue: int) -> bool:
    return any(line["move"] == "narrow" for line in _decisions(gh, cfg, repo, issue))


def resolve(gh, cfg, inputs: dict) -> Scope:
    """Bind acceptance to the task and start epoch; later decisions hold."""
    trusted = _decisions(gh, cfg, inputs["repo"], inputs["issue"])
    holds = held(gh, cfg, inputs)
    if not trusted:
        if holds:
            raise ScopeError("saved work awaits a new authenticated narrowing to reconcile its scope")
        return Scope("none")
    latest = trusted[-1]
    trigger = markers.parse_epoch(inputs["epoch"])
    if trigger is None or latest["at"] > trigger:
        raise ScopeError("the lead decision is newer than this attempt's start label")
    narrowed = [line for line in trusted if line["move"] == "narrow"]
    if holds and (not narrowed or narrowed[-1]["at"] <= max(holds)):
        raise ScopeError("saved work awaits a new authenticated narrowing to reconcile its scope")
    if not narrowed:
        return Scope("none")
    chosen = narrowed[-1]
    later = trusted[trusted.index(chosen) + 1:]
    if any(line["move"] not in ("open", "writer", "again") for line in later):
        raise ScopeError("a later lead ruling requires explicit acceptance scope reconciliation")
    if not chosen["request"] or not chosen["done_when"]:
        raise ScopeError("the narrowing has no lead request or acceptance")
    if (unstick.task_cutoff(chosen, chosen["card"], chosen["at"]) is None
            or chosen["task_hash"] != inputs["task_hash"]):
        raise ScopeError("the narrowing has no matching authenticated task snapshot; a fresh narrowing is required")
    identity = {key: chosen[key] for key in ("repo", "issue", "where", "request", "run", "why", "done_when")}
    identity.update({key: chosen[key] for key in unstick.TASK_FIELDS})
    identity.update(at=markers.iso(chosen["at"]), epoch=inputs["epoch"], task=inputs["task_hash"],
                    latest={key: latest[key] for key in ("move", "request", "run", "why", "done_when")}, latest_at=markers.iso(latest["at"]))
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return Scope(digest, chosen["why"], chosen["done_when"])


def check(scope: Scope, expected: str, archived: str | None = None) -> None:
    """A job output binds the current run; a checked archive binds a resume."""
    if expected != scope.digest:
        raise ScopeError("the effective scope changed after prepare or its binding is missing")
    if archived is not None and archived.strip() != scope.digest:
        # Old archives can carry on only where there is no narrowing to bless.
        if archived.strip() or scope.digest != "none":
            raise ScopeError("the saved work has no matching authenticated scope binding")


def published(gh, cfg, inputs: dict, head: str) -> list[str]:
    comments = runtime.ledger_comments(gh, cfg, "Reviews", direct=True, strict=True)
    found = []
    branch = ""
    for comment in comments:
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        if comment.get("updated_at") and comment.get("updated_at") != comment.get("created_at"):
            continue
        match = _PUBLISHED.fullmatch(comment.get("body") or "")
        if not match or match.group(1, 2, 3, 4, 5) != (inputs["repo"], str(inputs["issue"]), head, inputs["task_hash"], inputs["epoch"]):
            continue
        try:
            at = markers.parse_time(comment.get("created_at"))
        except (TypeError, ValueError):
            continue
        if not branch:
            branch = gh.repo(cfg.org, cfg.control_repo).get("default_branch") or "main"
        run = int(match.group(7))
        belongs = lambda item: item["kind"] == "work" and item["repo"] == inputs["repo"] and item["issue"] == int(inputs["issue"])
        if starts.checked_run(gh, cfg.org, cfg.control_repo, run, gh.workflow_run(cfg.org, cfg.control_repo, run),
                              ("work.yml",), branch, at=at, match=belongs):
            found.append(match.group(6))
    return found


def check_published(gh, cfg, inputs: dict, head: str, scope: Scope) -> None:
    bindings = published(gh, cfg, inputs, head)
    if scope.digest != "none" and scope.digest not in bindings:
        raise ScopeError("the published head has no matching authenticated acceptance scope")
    if bindings and scope.digest not in bindings:
        raise ScopeError("the published head's acceptance scope changed")


def publication_marker(inputs: dict, scope: Scope, head: str, run: int) -> str:
    text = (f"<!-- agent-effective-scope repo={inputs['repo']} issue={inputs['issue']} head={head} "
            f"task={inputs['task_hash']} epoch={inputs['epoch']} digest={scope.digest} run={run} -->")
    if not _PUBLISHED.fullmatch(text):
        raise ScopeError("invalid publication scope binding")
    return text


def hold_marker(inputs: dict, head: str, base: str, archive: str, run: int) -> str:
    text = (f"<!-- agent-scope-hold repo={inputs['repo']} issue={inputs['issue']} task={inputs['task_hash']} "
            f"epoch={inputs['epoch']} head={head} base={base} archive={archive} run={run} -->")
    if not _HELD.fullmatch(text):
        raise ScopeError("invalid scope hold archive binding")
    return text


def held(gh, cfg, inputs: dict) -> list:
    result = []
    for comment in runtime.ledger_comments(gh, cfg, "Reviews", direct=True, strict=True):
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        if comment.get("updated_at") and comment.get("updated_at") != comment.get("created_at"):
            continue
        match = _HELD.search(comment.get("body") or "")
        if not match or match.group(1, 2) != (inputs["repo"], str(inputs["issue"])):
            continue
        try:
            at = markers.parse_time(comment.get("created_at"))
        except (TypeError, ValueError):
            continue
        branch = gh.repo(cfg.org, cfg.control_repo).get("default_branch") or "main"
        run = int(match.group(8))
        belongs = lambda item: item["kind"] == "work" and item["repo"] == inputs["repo"] and item["issue"] == int(inputs["issue"])
        if starts.checked_run(gh, cfg.org, cfg.control_repo, run, gh.workflow_run(cfg.org, cfg.control_repo, run),
                              ("work.yml",), branch, at=at, match=belongs):
            result.append(at)
    return result


def resolve_review(gh, cfg, inputs: dict, head: str, *, target=None) -> Scope:
    from . import scopereconcile
    reconciled = scopereconcile.resolve(target or gh, gh, cfg, inputs, head)
    return reconciled if reconciled is not None else resolve(gh, cfg, inputs)


def check_review(gh, cfg, inputs: dict, head: str, scope: Scope, *, target=None) -> None:
    if scope.reconciliation:
        current = resolve_review(gh, cfg, inputs, head, target=target)
        check(current, scope.digest)
    else:
        check_published(gh, cfg, inputs, head, scope)
