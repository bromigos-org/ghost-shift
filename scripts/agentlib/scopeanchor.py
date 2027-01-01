"""Exact existing-head provenance for review-only acceptance transitions."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime

from . import effectivescope, keptverdict, ledgerread, markers, runtime, starts, task, trackers
from .config import Config
from .github import ACTIONS_BOT, GitHub


@dataclass(frozen=True, slots=True)
class Target:
    repo: str
    issue: int
    pr: int
    head: str
    task_hash: str
    epoch: str

    def inputs(self) -> dict:
        return {"repo": self.repo, "issue": self.issue, "pr": self.pr,
                "task_hash": self.task_hash, "epoch": self.epoch}

    @classmethod
    def parse(cls, value: dict) -> Target:
        if not isinstance(value, dict) or set(value) != {"repo", "issue", "pr", "head", "task_hash", "epoch"}:
            raise effectivescope.ScopeError("invalid reconciliation target")
        if value.get("epoch") in ("", "0"):
            raise effectivescope.ScopeError("same-head review needs an authenticated original attempt epoch; a current label or later review run cannot supply it")
        for key, pattern in (("repo", r"[A-Za-z0-9._-]{1,100}"), ("head", r"[0-9a-f]{40}"),
                             ("task_hash", r"[0-9a-f]{32}"), ("epoch", r"[0-9]{8}T[0-9]{6}Z")):
            if not isinstance(value[key], str) or not re.fullmatch(pattern, value[key]):
                raise effectivescope.ScopeError("invalid reconciliation target")
        if any(type(value[key]) is not int or value[key] <= 0 for key in ("issue", "pr")):
            raise effectivescope.ScopeError("invalid reconciliation target number")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class Anchor:
    kind: str
    run: int
    digest: str
    scope: str
    artifact: int = 0

    @classmethod
    def parse(cls, value: dict) -> Anchor:
        if not isinstance(value, dict) or set(value) != {"kind", "run", "digest", "scope", "artifact"}:
            raise effectivescope.ScopeError("invalid existing-head anchor")
        if (value["kind"] not in ("publication", "kept-verdict")
                or type(value["run"]) is not int or value["run"] <= 0
                or type(value["artifact"]) is not int or value["artifact"] < 0
                or not isinstance(value["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["digest"])
                or not isinstance(value["scope"], str) or not re.fullmatch(r"none|[0-9a-f]{64}", value["scope"])
                or (value["kind"] == "publication" and (value["artifact"] or value["scope"] == "none"))
                or (value["kind"] == "kept-verdict" and not value["artifact"])):
            raise effectivescope.ScopeError("invalid existing-head anchor")
        return cls(**value)


def current(gh: GitHub, control: GitHub, cfg: Config, target: Target) -> None:
    """Reject moved heads and task edits, including changed-then-reverted text."""
    pull = gh.pull(cfg.org, target.repo, target.pr)
    if (pull.get("state") != "open" or pull.get("draft")
            or (pull.get("user") or {}).get("login") != cfg.bot_login
            or (pull.get("head") or {}).get("sha") != target.head
            or markers.issue_from_branch((pull.get("head") or {}).get("ref", "")) != target.issue):
        raise effectivescope.ScopeError("the reconciliation's exact issue/head mapping changed")
    since = markers.parse_epoch(target.epoch)
    if since is None:
        raise effectivescope.ScopeError("the existing head has no original epoch")
    # The ticket as GitHub has it now, never memory (the incremental Plan's or the tick's own).
    fresh = getattr(gh, "fresh_issue", None)
    item = fresh(cfg.org, target.repo, target.issue) if callable(fresh) else gh.issue(cfg.org, target.repo, target.issue)
    vouched = trackers.trusted_vouch(control, cfg, target.repo, target.issue, runtime.now()) if (item.get("user") or {}).get("login") == cfg.bot_login else ""
    for cutoff in (since, runtime.now()):
        if task.read(gh, cfg, target.repo, item, cutoff, vouched).fingerprint != target.task_hash:
            raise effectivescope.ScopeError("the task changed since the existing head's attempt")
    for edit in gh.issue_edits(cfg.org, target.repo, target.issue):
        try:
            at = markers.parse_time(edit.get("at"))
        except (TypeError, ValueError) as error:
            raise effectivescope.ScopeError("the task edit history is incomplete") from error
        if edit.get("deleted_at") or at > since:
            raise effectivescope.ScopeError("the task was edited after the existing head's attempt")
    for event in gh.issue_events(cfg.org, target.repo, target.issue):
        if event.get("event") == "renamed":
            try:
                at = markers.parse_time(event.get("created_at"))
            except (TypeError, ValueError) as error:
                raise effectivescope.ScopeError("the title edit history is incomplete") from error
            if at > since:
                raise effectivescope.ScopeError("the task title changed after the existing head's attempt")
    for comment in gh.comments(cfg.org, target.repo, target.issue):
        if ((comment.get("user") or {}).get("login") in cfg.allowed_actors
                and "agent-may-edit:" in (comment.get("body") or "")
                and comment.get("updated_at") != comment.get("created_at")):
            raise effectivescope.ScopeError("an acceptance permission comment has an edit history")


def verify(gh: GitHub, cfg: Config, target: Target, anchor: Anchor, *, before: datetime | None = None) -> None:
    """Read the exact immutable publication or digest-checked kept artifact."""
    if anchor.kind == "kept-verdict" and keptverdict.none_here(cfg.control_repo):
        raise effectivescope.ScopeError("no kept verdicts on the forge: a kept-verdict anchor is never trusted there")
    before = before or runtime.now()
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
    run = gh.workflow_run(cfg.org, cfg.control_repo, anchor.run)
    if anchor.kind == "publication":
        text = effectivescope.publication_marker(target.inputs(), effectivescope.Scope(anchor.scope), target.head, anchor.run)
        if hashlib.sha256(text.encode()).hexdigest() != anchor.digest:
            raise effectivescope.ScopeError("the publication anchor identity changed")
        belongs = lambda value: value["kind"] == "work" and value["repo"] == target.repo and value["issue"] == target.issue
        # The store's copy only as an index (ledgerread.matching): each line with this exact text is GitHub's own,
        # read by its id, or the tail's (2026-12-21: this read the Reviews ledger whole, about 25 pages, in every
        # work run's publish, a third of the App's hour with the work runs' other reads).
        for comment in ledgerread.matching(gh, cfg, "Reviews", text):
            if ((comment.get("user") or {}).get("login") != ACTIONS_BOT or comment.get("body") != text
                    or not effectivescope.unedited(comment)):
                continue
            try:
                at = markers.parse_time(comment.get("created_at"))
            except (TypeError, ValueError):
                continue
            if at <= before and starts.checked_run(gh, cfg.org, cfg.control_repo, anchor.run, run, ("work.yml",), branch, at=at, match=belongs, forge_files=starts.FORGE_FINISH):
                return
        raise effectivescope.ScopeError("the exact authenticated publication anchor is unavailable")
    belongs = lambda value: value["kind"] == "review" and value["repo"] == target.repo and value["pr"] == target.pr and value["sha"] == target.head
    if (not isinstance(run, dict) or run.get("conclusion") != "failure" or not starts.checked_run(
            gh, cfg.org, cfg.control_repo, anchor.run, run, ("review.yml",), branch, match=belongs)):
        raise effectivescope.ScopeError("the kept verdict's original review run is not authenticated")
    artifact = next((value for value in gh.run_artifacts(cfg.org, cfg.control_repo, anchor.run)
                     if value.get("id") == anchor.artifact), None)
    if artifact is None or artifact.get("digest") != "sha256:" + anchor.digest or keptverdict.pick([artifact]) is None:
        raise effectivescope.ScopeError("the exact kept verdict artifact is unavailable")
    try:
        created = markers.parse_time(artifact.get("created_at"))
    except (TypeError, ValueError) as error:
        raise effectivescope.ScopeError("the kept verdict artifact has no creation time") from error
    if created > before:
        raise effectivescope.ScopeError("the kept verdict did not exist at the reconciliation decision")
    raw = gh.artifact_zip(cfg.org, cfg.control_repo, anchor.artifact, keptverdict.MAX_BYTES)
    saved, why = keptverdict.read(raw, artifact, anchor.run, target.repo, target.pr, target.issue, target.head)
    if saved is None or saved.binding != keptverdict.Binding(target.task_hash, target.epoch, anchor.scope):
        raise effectivescope.ScopeError("the kept verdict has no matching original binding: " + why)


def discover(gh: GitHub, cfg: Config, target: Target, runs: tuple[int, ...] = ()) -> Anchor:
    """Select one strong anchor; Starts alone never attest to saved bytes."""
    # Only this target's publication lines, each GitHub's own (ledgerread.matching, as `verify`).
    token = (f"<!-- agent-effective-scope repo={target.repo} issue={target.issue} head={target.head} "
             f"task={target.task_hash} epoch={target.epoch} ")
    for comment in reversed(ledgerread.matching(gh, cfg, "Reviews", token)):
        text = comment.get("body") or ""
        match = effectivescope._PUBLISHED.fullmatch(text)
        if match and match.group(1, 2, 3, 4, 5) == (target.repo, str(target.issue), target.head, target.task_hash, target.epoch):
            anchor = Anchor("publication", int(match.group(7)), hashlib.sha256(text.encode()).hexdigest(), match.group(6))
            verify(gh, cfg, target, anchor)
            return anchor
    for run in ([] if keptverdict.none_here(cfg.control_repo) else runs[:keptverdict.MOST_RUNS]):
        artifact = keptverdict.pick(gh.run_artifacts(cfg.org, cfg.control_repo, run))
        if artifact is None:
            continue
        raw = gh.artifact_zip(cfg.org, cfg.control_repo, artifact["id"], keptverdict.MAX_BYTES)
        saved, _ = keptverdict.read(raw, artifact, run, target.repo, target.pr, target.issue, target.head)
        if saved is not None and saved.binding and (saved.binding.task_hash, saved.binding.epoch) == (target.task_hash, target.epoch):
            anchor = Anchor("kept-verdict", run, hashlib.sha256(raw).hexdigest(), saved.binding.scope_digest, artifact["id"])
            verify(gh, cfg, target, anchor)
            return anchor
    raise effectivescope.ScopeError("same-head review needs an authenticated publication or bound kept verdict artifact")
