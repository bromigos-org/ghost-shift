from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from . import brokerclient, effectivescope, homes, keptverdict, labgate, ledgerread, ledgerstore, ledgerwrite, markers, mergequeue, pullkeys, runtime, starts, task, trackers
from .config import Config
from .github import ACTIONS_BOT, GitHub, GitHubError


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
    # A Plane item's work with no issue (issue 0; P4b 3c-5): its subject, `plane:<REF>`.
    subject: str = ""
    # Where the pull request lives (agentlib/pullkeys.py): GitHub's unless said. A forge pull request's approval
    # is a line in the store, written by the broker; nothing here ever reads one, or takes a GitHub line for it.
    place: str = pullkeys.GITHUB

    def __post_init__(self) -> None:
        if (any(not isinstance(value, str) for value in (self.repo, self.head, self.task_hash, self.epoch, self.scope_digest, self.subject))
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", self.repo)
                or isinstance(self.issue, bool) or not isinstance(self.issue, int)
                or (self.issue <= 0 if not self.subject else (self.issue != 0 or not markers.SUBJECT_RE.fullmatch(self.subject)))
                or isinstance(self.pr, bool) or not isinstance(self.pr, int) or not 0 < self.pr < 10 ** 10
                or not re.fullmatch(r"[0-9a-f]{40}", self.head)
                or isinstance(self.run, bool) or not isinstance(self.run, int) or self.run < 0
                or not re.fullmatch(r"(?:[0-9a-f]{32})?", self.task_hash)
                or not re.fullmatch(r"0|[0-9]{8}T[0-9]{6}Z", self.epoch)
                or not re.fullmatch(r"(?:none|[0-9a-f]{64})?", self.scope_digest)
                or self.place not in pullkeys.PLACES):
            raise effectivescope.ScopeError("invalid approval scope hints")

    @property
    def key(self) -> "pullkeys.PullKey":
        return pullkeys.PullKey(self.place, self.repo, self.pr)


def approval_for(repo: str, pr, **fields) -> Approval:
    """An Approval of the pull request an action names: `pr` a number (GitHub's, as every action before the
    forge) or a key (`forge:agents!12`, `github:agents!12`, or the old `control#12`), which must name `repo`."""
    if isinstance(pr, str):
        try:
            key = pullkeys.parse(pr)
        except ValueError as error:
            raise effectivescope.ScopeError(f"not a pull request's key: {error}") from None
        if key.repo != repo:
            raise effectivescope.ScopeError("the pull request's key names another repository")
        return Approval(repo, pr=key.number, place=key.place, **fields)
    return Approval(repo, pr=pr, **fields)


def _github_only(approval: Approval) -> None:
    if approval.place != pullkeys.GITHUB:
        raise effectivescope.ScopeError("a forge pull request's approval is the store's line, read by the forge's lane, never GitHub's ledger")


def verdict_lines(control: GitHub, cfg: Config, head: str) -> list:
    """This commit's verdict lines on the Reviews ledger, each as GitHub has it now (ledgerread.matching), and
    only those never edited (effectivescope.unedited, with the edit slack every ledger reader allows). An
    edited line counts for nothing here, whatever it says now: markers.ledger_entries drops an edited line
    only while it still names a scope, and one edited to drop its `scope=none` would read as an unedited line
    from before scopes (control#4508, Astra). An unedited line from before scopes still counts."""
    fresh = [comment for comment in ledgerread.matching(control, cfg, "Reviews", f"sha={head}") if effectivescope.unedited(comment)]
    return markers.ledger_entries(fresh, ACTIONS_BOT)


def check(target: GitHub, control: GitHub, cfg: Config, approval: Approval, shipped: tuple[str, str] | None = None, fresh: bool = False) -> None:
    """Revalidate queue/plan hints from trusted state immediately before merging.

    The caller supplies the company's trusted config and keeps ordinary merge
    policy checks. This authorizes no scope transition or writer recovery.

    `shipped`: (the pull request's head, the lab head's base) for a forge-shipped pull request, the merge queue
    App's, whose approval is at the lab head `approval.head` (agentlib/labgate.py): its proof, read again here,
    must name that head, this commit and that base, and the approving verdict that base. `fresh`: the approval is
    instead a fresh review of the pull request's own head (`approval.head`, planner `fresh_lab_review`): only from a
    review run of that commit, by another family than the writer it was told, with the proof read again for that head;
    a narrowed scope is the one published for the lab head the proof names.
    """
    _github_only(approval)
    org, repo = cfg.org, approval.repo
    pull = target.pull(org, repo, approval.pr)
    opener, head_sha = (mergequeue.app(cfg), shipped[0]) if shipped else (cfg.bot_login, approval.head)
    if (pull.get("state") != "open" or pull.get("draft") or (pull.get("head") or {}).get("sha") != head_sha
            or not opener or (pull.get("user") or {}).get("login") != opener
            or markers.issue_from_branch((pull.get("head") or {}).get("ref", "")) != approval.issue):
        raise effectivescope.ScopeError("the pull request changed after approval selection")
    if shipped:
        if mergequeue.SHIPPED_LABEL not in {label.get("name") for label in pull.get("labels") or []}:
            raise effectivescope.ScopeError("the forge-shipped pull request lost its label")
        comments = target.comments(org, repo, approval.pr)
        edited = target.edited_comments([c.get("node_id") for c in labgate.proof_comments(comments, mergequeue.app(cfg))])
        proof, why = labgate.proof_for(comments, mergequeue.app(cfg), head_sha, approval.issue, edited)
        # The approval's commit: the lab head the proof names, or for a fresh review the pull request's own head.
        if proof is None or proof["base"] != shipped[1] or (approval.head != head_sha if fresh else proof["head"] != approval.head):
            raise effectivescope.ScopeError(f"the merge queue's proof does not hold: {why or 'it names another lab head or base'}")
    elif fresh:
        raise effectivescope.ScopeError("a fresh review of a pull request's own head counts only for a forge-shipped one")
    scope_head = proof["head"] if fresh else approval.head
    if approval.scope_digest in ("", "none") and not effectivescope.has_narrowing(control, cfg, repo, approval.issue):
        # No narrowed scope: still the approval's verdict line as GitHub has it now, by its id (below), never the
        # store's copy, which keeps no edit time (control#4507: Plan may read a copy up to a day old). An edited
        # approval (markers.ledger_entries drops an edited line with a scope), one gone, or a later verdict on this
        # commit stops the merge, by the same checks as a narrowed approval's. An action naming no approved run
        # (none the planner writes) is checked as before: not at all.
        if not approval.run:
            if shipped:
                raise effectivescope.ScopeError("a forge-shipped pull request merges only on a named approving run")
            return
        _check_verdict(target, control, cfg, approval, ("", "none"), base=None if fresh else _reviewed(target, cfg, repo, pull, shipped), fresh=fresh)
        return
    current = target.issue(org, repo, approval.issue)
    vouched = trackers.trusted_vouch(control, cfg, repo, approval.issue, runtime.now()) if (current.get("user") or {}).get("login") == cfg.bot_login else ""
    fingerprint = task.read(target, cfg, repo, current, markers.parse_epoch(approval.epoch), vouched).fingerprint
    if not approval.task_hash or fingerprint != approval.task_hash:
        raise effectivescope.ScopeError("the narrowed task changed after planning")
    inputs = {"repo": repo, "issue": approval.issue, "pr": approval.pr, "epoch": approval.epoch, "task_hash": fingerprint}
    scope = effectivescope.resolve_review(control, cfg, inputs, scope_head, target=target)
    effectivescope.check(scope, approval.scope_digest)
    effectivescope.check_review(control, cfg, inputs, scope_head, scope, target=target)
    _check_verdict(target, control, cfg, approval, (scope.digest, *scope.earlier), base=None if fresh else _reviewed(target, cfg, repo, pull, shipped), fresh=fresh)


def _reviewed(target: GitHub, cfg: Config, repo: str, pull: dict, shipped: tuple[str, str] | None):
    """For a forge-shipped pull request: whether a verdict's base reviewed the change its proof shows, by GitHub's own
    comparisons now (labgate.reviewed_against), the planner's rule; None for any other pull request."""
    if not shipped:
        return None
    seen: dict = {}
    branch = str((pull.get("base") or {}).get("ref") or "")

    def reviewed(verdict_base: str) -> bool:
        try:
            return labgate.reviewed_against(target, cfg.org, repo, branch, shipped[1], verdict_base, seen)
        except GitHubError as error:
            raise effectivescope.ScopeError(f"whether the review's base comes after the proof's could not be read ({error.status})") from None
    return reviewed


def _check_verdict(target: GitHub, control: GitHub, cfg: Config, approval: Approval, digests: tuple[str, ...], base=None, fresh: bool = False) -> None:
    """The latest of this commit's verdicts for the approval's issue with one of these scope digests (the planner's
    `verdicts` reads the same: `Scope.covers`), each line as
    GitHub has it now, whose writing run checks out, is the mergeable approval the plan chose."""
    org, repo = cfg.org, approval.repo
    # Only the verdicts on this commit (`sha=<head>`, a field of every verdict line), each as GitHub has
    # it now (ledgerread.matching: the store's copy only says which to read; without one, GitHub's whole
    # strict read as before). 2026-12-15: the tick's Act read the Reviews ledger whole for each queued
    # merge, ~48 pages each, on the workflow's own token.
    entries = keptverdict.without_kept(verdict_lines(control, cfg, approval.head), cfg.control_repo)
    # A forge-shipped pull request's (`base`, `_reviewed`): only the verdicts against a base that reviewed the change its
    # proof shows, as the planner reads them.
    selected = [entry for entry in entries if entry.repo == repo and entry.issue == approval.issue and entry.sha == approval.head
                and entry.verdict != "unavailable" and entry.scope_digest in digests and (base is None or base(entry.base))]
    branch = starts.own_branch(control, org, cfg.control_repo)
    valid = []
    for entry in selected:
        matches = lambda value: ((value["kind"] == "work" and value["repo"] == repo and value["issue"] == approval.issue and not fresh)
                                  or (value["kind"] == "review" and value["repo"] == repo and value["sha"] == approval.head
                                      and value["pr"] == approval.pr and starts.ticket_is(value, approval.issue)))
        if fresh and (entry.posted or not _another_family(cfg, entry)):
            continue
        if entry.posted and not starts.checked_run(control, org, cfg.control_repo, entry.posted,
                control.workflow_run(org, cfg.control_repo, entry.posted), ("tick.yml",), branch, at=entry.at):
            continue
        if starts.checked_run(control, org, cfg.control_repo, entry.run, control.workflow_run(org, cfg.control_repo, entry.run),
                ("review.yml",) if entry.posted else ("work.yml", "review.yml"), branch, at=None if entry.posted else entry.at, match=matches):
            valid.append(entry)
    if not valid or not valid[-1].mergeable or valid[-1].run != approval.run:
        raise effectivescope.ScopeError("the selected approval has no current authenticated scope binding")
    _never_edited(target, control, cfg, approval, valid[-1])



def _another_family(cfg: Config, entry) -> bool:
    """A fresh review's line names the writer family it was told, and its reviewer is of a known other family."""
    from .verdict import model_family
    reviewer = model_family(entry.model, cfg.review_model_families) if entry.model else "unknown"
    return bool(entry.writer) and reviewer not in ("unknown", entry.writer)


def _asked_before(entry) -> bool:
    """On the lab's forge there is no GitHub to ask. An approval that is a comment from before the engine moved counts when GitHub
    said, at the last whole copy, that nobody ever edited it (ledgerstore.CHECKED_LEDGER), and for that very text only."""
    part = (runtime.STORE_LEDGERS or {}).get("reviews")
    said = part.get("checked") if isinstance(part, dict) else None
    if not isinstance(said, dict) or not 0 < entry.comment < ledgerstore.DIRECT_ID_BASE:
        return False
    texts = [line["body"] for line in part.get("lines") or () if isinstance(line, dict) and line.get("key") == f"gh-{entry.comment}"
             and line.get("comment_id") == entry.comment and isinstance(line.get("body"), str)]
    return len(texts) == 1 and said.get(str(entry.comment)) == ledgerstore.digest(texts[0])


def _written_there(cfg: Config, approval: Approval, entry) -> dict | None:
    """On the lab's forge: an approval in a direct line of the store, which nobody can edit: that line, or None. Only one a review's last
    run on the forge wrote itself, started for this pull request at exactly this commit, by the store's word of that very line (its
    `writer`: the account broker proved the run before it took the line). The same proof the merge line asks for (approvals.py `_ran_there`)."""
    part = (runtime.STORE_LEDGERS or {}).get("reviews")
    if not isinstance(part, dict) or entry.comment < ledgerstore.DIRECT_ID_BASE or entry.posted:
        return None
    lines = [line for line in part.get("lines") or () if isinstance(line, dict) and line.get("comment_id") == entry.comment]
    writer = lines[0].get("writer") if len(lines) == 1 else None
    if not isinstance(writer, dict) or not str(lines[0].get("key") or "").startswith("st-") or lines[0].get("copied"):
        return None
    if ((writer.get("place"), writer.get("workflow")) != ("forge", starts.FORGE_REVIEW) or writer.get("repository")
            or type(writer.get("run")) is not int or not 0 < writer["run"] == entry.run):
        return None
    began = ledgerread._started_for(cfg.control_repo, writer.get("started"))
    mine = (began and began["kind"] == "review" and entry.sha == approval.head
            and (began["repo"], began["pr"], began["sha"]) == (approval.repo, approval.pr, approval.head)
            and starts.ticket_is(began, approval.issue, approval.subject))
    return lines[0] if mine else None


def _stands(cfg: Config, approval: Approval, entry) -> None:
    """For a tick at GitHub, about a change that lives on the lab's forge: its approval is a line of the store, and no comment GitHub
    could be asked about. So that line must be one a review on the forge wrote for this commit (`_written_there`), and the store is asked
    about it now, as GitHub is about a comment: that it still has it, with the very text the tick read, and that nobody took it back.
    No answer is "not known yet", never yes. It lands nothing: the forge's lane proves the approval itself again."""
    line = _written_there(cfg, approval, entry)
    if line is None:
        raise effectivescope.ScopeError("no review on the forge wrote the approving line for this commit")
    try:
        kept, back = ledgerwrite.as_kept("reviews", line)
    except ledgerwrite.NotSaid as error:
        raise effectivescope.ScopeError(f"whether the approving line stands is not known yet ({error})") from None
    if back:
        raise effectivescope.ScopeError("the approving line was taken back")
    if kept != hashlib.sha256(line["body"].encode("utf-8")).hexdigest():
        raise effectivescope.ScopeError("the approving line is not as it was written")


def _never_edited(target: GitHub, control: GitHub, cfg: Config, approval: Approval, entry) -> None:
    """The approving line, never edited by GitHub's own record: a REST time is to the second, and the ledger readers
    allow a little more, so an edit just after it was written would not show there (Astra, 2026-12-22)."""
    if brokerclient.on_forge():
        if not _asked_before(entry) and not _written_there(cfg, approval, entry):
            raise effectivescope.ScopeError("nothing here says that nobody edited the approving line")
        return
    node = getattr(entry, "node_id", "")
    if not node and entry.comment >= ledgerstore.DIRECT_ID_BASE and homes.on_forge(target, approval.repo):
        return _stands(cfg, approval, entry)
    if not node:
        raise effectivescope.ScopeError("the approving line cannot be told apart from an edited one")
    try:
        edited = control.edited_comments([node])
    except GitHubError as error:
        raise effectivescope.ScopeError(f"whether the approving line was edited could not be read ({error.status})") from None
    if edited:
        raise effectivescope.ScopeError("the approving line was edited")


def check_subject(target: GitHub, control: GitHub, cfg: Config, approval: Approval) -> None:
    """`check` for a Plane item's pull request with no issue (P4b 3c-5),
    immediately before merging: the pull request is still the bot's, open,
    not a draft, at the approved head, from the subject's own branch; the
    approval names no narrowed scope (an item's work has none) and a task;
    and the Reviews ledger's latest verdict of that head by that subject,
    from a work run of the subject or a review run of that commit that
    checks out, is the low-risk approval the plan chose. The item's text
    was checked by the planner against its run's start this tick (the
    broker is not reachable from here)."""
    _github_only(approval)
    org, repo = cfg.org, approval.repo
    if not approval.subject:
        raise effectivescope.ScopeError("an item's approval names its subject")
    pull = target.pull(org, repo, approval.pr)
    if (pull.get("state") != "open" or pull.get("draft") or (pull.get("head") or {}).get("sha") != approval.head
            or (pull.get("user") or {}).get("login") != cfg.bot_login
            or (pull.get("head") or {}).get("ref", "") != markers.branch_for_subject(approval.subject)):
        raise effectivescope.ScopeError("the pull request changed after approval selection")
    if approval.scope_digest not in ("", "none") or not re.fullmatch(r"[0-9a-f]{32}", approval.task_hash):
        raise effectivescope.ScopeError("an item's approval names no narrowed scope and its task")
    # Only the verdicts on this commit (`sha=<head>`, a field of every verdict line), each as GitHub has
    # it now (ledgerread.matching: the store's copy only says which to read; without one, GitHub's whole
    # strict read as before). 2026-12-15: the tick's Act read the Reviews ledger whole for each queued
    # merge, ~48 pages each, on the workflow's own token.
    entries = keptverdict.without_kept(verdict_lines(control, cfg, approval.head), cfg.control_repo)
    selected = [entry for entry in entries if entry.repo == repo and entry.issue == 0 and entry.subject == approval.subject
                and entry.sha == approval.head and entry.verdict != "unavailable" and entry.scope_digest in ("", "none")]
    branch = starts.own_branch(control, org, cfg.control_repo)
    valid = []
    for entry in selected:
        matches = lambda value: ((value["kind"] == "work" and value["repo"] == repo and not value["issue"] and value.get("subject") == approval.subject)
                                  or (value["kind"] == "review" and value["repo"] == repo and value["sha"] == approval.head
                                      and value["pr"] == approval.pr and starts.ticket_is(value, 0, approval.subject)))
        if entry.posted and not starts.checked_run(control, org, cfg.control_repo, entry.posted,
                control.workflow_run(org, cfg.control_repo, entry.posted), ("tick.yml",), branch, at=entry.at):
            continue
        if starts.checked_run(control, org, cfg.control_repo, entry.run, control.workflow_run(org, cfg.control_repo, entry.run),
                ("review.yml",) if entry.posted else ("work.yml", "review.yml"), branch, at=None if entry.posted else entry.at, match=matches):
            valid.append(entry)
    if not valid or not valid[-1].mergeable or valid[-1].run != approval.run:
        raise effectivescope.ScopeError("the selected approval has no current authenticated binding to the item's work")
    _never_edited(target, control, cfg, approval, valid[-1])
