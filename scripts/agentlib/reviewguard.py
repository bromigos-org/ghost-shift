from __future__ import annotations

import re
from dataclasses import dataclass

from . import effectivescope, markers, runtime, starts, task, trackers
from .config import Config
from .github import ACTIONS_BOT, GitHub


@dataclass(frozen=True, slots=True)
class Approval:
    repo: str
    issue: int
    pr: int
    head: str
    run: int
    task_hash: str = ""
    epoch: str = "0"
    scope_digest: str = ""

    def __post_init__(self) -> None:
        if (any(not isinstance(value, str) for value in (self.repo, self.head, self.task_hash, self.epoch, self.scope_digest))
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", self.repo)
                or isinstance(self.issue, bool) or not isinstance(self.issue, int) or self.issue <= 0
                or isinstance(self.pr, bool) or not isinstance(self.pr, int) or self.pr <= 0
                or not re.fullmatch(r"[0-9a-f]{40}", self.head)
                or isinstance(self.run, bool) or not isinstance(self.run, int) or self.run < 0
                or not re.fullmatch(r"(?:[0-9a-f]{32})?", self.task_hash)
                or not re.fullmatch(r"0|[0-9]{8}T[0-9]{6}Z", self.epoch)
                or not re.fullmatch(r"(?:none|[0-9a-f]{64})?", self.scope_digest)):
            raise effectivescope.ScopeError("invalid approval scope hints")


def check(target: GitHub, control: GitHub, cfg: Config, approval: Approval) -> None:
    """Revalidate queue/plan hints from trusted state immediately before merging.

    The caller supplies the company's trusted config and keeps ordinary merge
    policy checks. This authorizes no scope transition or writer recovery.
    """
    org, repo = cfg.org, approval.repo
    pull = target.pull(org, repo, approval.pr)
    if (pull.get("state") != "open" or pull.get("draft") or (pull.get("head") or {}).get("sha") != approval.head
            or (pull.get("user") or {}).get("login") != cfg.bot_login
            or markers.issue_from_branch((pull.get("head") or {}).get("ref", "")) != approval.issue):
        raise effectivescope.ScopeError("the pull request changed after approval selection")
    if approval.scope_digest in ("", "none") and not effectivescope.has_narrowing(control, cfg, repo, approval.issue):
        return
    current = target.issue(org, repo, approval.issue)
    vouched = trackers.trusted_vouch(control, cfg, repo, approval.issue, runtime.now()) if (current.get("user") or {}).get("login") == cfg.bot_login else ""
    fingerprint = task.read(target, cfg, repo, current, markers.parse_epoch(approval.epoch), vouched).fingerprint
    if not approval.task_hash or fingerprint != approval.task_hash:
        raise effectivescope.ScopeError("the narrowed task changed after planning")
    inputs = {"repo": repo, "issue": approval.issue, "pr": approval.pr, "epoch": approval.epoch, "task_hash": fingerprint}
    scope = effectivescope.resolve_review(control, cfg, inputs, approval.head, target=target)
    effectivescope.check(scope, approval.scope_digest)
    effectivescope.check_review(control, cfg, inputs, approval.head, scope, target=target)
    entries = markers.ledger_entries(runtime.ledger_comments(control, cfg, "Reviews", direct=True, strict=True), ACTIONS_BOT)
    selected = [entry for entry in entries if entry.repo == repo and entry.issue == approval.issue and entry.sha == approval.head
                and entry.verdict != "unavailable" and entry.scope_digest == scope.digest]
    branch = control.repo(org, cfg.control_repo).get("default_branch") or "main"
    valid = []
    for entry in selected:
        matches = lambda value: ((value["kind"] == "work" and value["repo"] == repo and value["issue"] == approval.issue)
                                  or (value["kind"] == "review" and value["repo"] == repo and value["sha"] == approval.head
                                      and value["pr"] == approval.pr))
        if entry.posted and not starts.checked_run(control, org, cfg.control_repo, entry.posted,
                control.workflow_run(org, cfg.control_repo, entry.posted), ("tick.yml",), branch, at=entry.at):
            continue
        if starts.checked_run(control, org, cfg.control_repo, entry.run, control.workflow_run(org, cfg.control_repo, entry.run),
                ("review.yml",) if entry.posted else ("work.yml", "review.yml"), branch, at=None if entry.posted else entry.at, match=matches):
            valid.append(entry)
    if not valid or not valid[-1].mergeable or valid[-1].run != approval.run:
        raise effectivescope.ScopeError("the selected approval has no current authenticated scope binding")
