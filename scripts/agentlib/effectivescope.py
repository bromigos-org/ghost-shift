"""Authenticated acceptance narrowing, separate from permission to edit files."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from . import ledgerread, markers, runtime, starts, unstick
from .github import ACTIONS_BOT

FILE = "effective-scope.txt"
# `issue=0`: work with no issue (a Plane item's, P4b 3c-2), bound by its head, task and epoch like any other.
_PUBLISHED = re.compile(r"\A<!-- agent-effective-scope repo=([A-Za-z0-9._-]{1,100}) issue=(0|[1-9][0-9]{0,8}) head=([0-9a-f]{40}) task=([0-9a-f]{32}) epoch=([0-9]{8}T[0-9]{6}Z) digest=([0-9a-f]{64}) run=([0-9]{1,15}) -->\Z")
_HELD = re.compile(r"^<!-- agent-scope-hold repo=([A-Za-z0-9._-]{1,100}) issue=([1-9][0-9]{0,8}) task=([0-9a-f]{32}) epoch=([0-9]{8}T[0-9]{6}Z) head=([0-9a-f]{40}) base=([0-9a-f]{40}) archive=([0-9a-f]{64}) run=([0-9]{1,15}) -->$", re.M)


class ScopeError(Exception):
    """The attempt's acceptance scope cannot be established unchanged."""


class StaleAttempt(ScopeError):
    """A lead decision that changes acceptance came after this attempt's
    start label: the attempt is stale, not the decision. The planner starts
    it again (a fresh start label, so a fresh epoch) rather than holding it
    (planner `rescope_restart`); a run already going stops here, as before.
    `at` is the decision's time."""

    def __init__(self, at):
        super().__init__("the lead decision is newer than this attempt's start label")
        self.at = at


# Moves that keep the ticket's acceptance as it was (a file opened, the other
# writer, the ladder's one more try, an order to read the lab's log): one newer than the attempt's start
# label does not make the attempt stale. `open` keeps the start label on by
# design (its grant is for that labelling), so it is always newer than the
# attempt it opens a file for; `writer`, `again` and `look` start the ticket again anyway.
KEEPS_ACCEPTANCE = ("open", "writer", "again", "look", "same", "freed")


def unedited(comment: dict) -> bool:
    """Never edited, as the planner counts an Unstick line (unstick.lines,
    and the keeper, stall and ticket ledgers alike): an updated_at up to
    unstick's edit slack after created_at is no edit. Exact equality here
    dropped a narrowing from the run's scope that the planner counted and
    restarted the ticket on, so the writer was given the original ticket
    under a "VECTOR narrowed this" comment."""
    created, updated = comment.get("created_at"), comment.get("updated_at")
    if not updated or updated == created:
        return True
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() <= unstick.EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class Scope:
    digest: str
    why: str = ""
    done_when: str = ""
    reconciliation: str = ""
    review_since: str = ""
    # When the lead decided the narrowing (ISO), for the system's own words to the writer and the reviewer.
    decided: str = ""
    # The digests given out earlier under this same narrowing, task and epoch: before the lead opened a file, named
    # another writer or started it again (KEEPS_ACCEPTANCE), none of which changes what is asked.
    earlier: tuple = ()
    # The same digests under GitHub's number, of a ticket that moved to the lab's forge: they prove a published head
    # (`check_published`, by its whole commit) and nothing else, no verdict and no saved work.
    moved: tuple = ()

    def covers(self, digest: str) -> bool:
        """Was this digest given for the acceptance in force now? The one answer for saved work, a running attempt,
        a published head and a verdict, in the planner and in Act's merge check alike. The digest binds the
        narrowing, the task and the epoch, so one from another of any of them is never covered."""
        return digest in (self.digest, *self.earlier)

    def body(self, original: str) -> str:
        if not self.done_when:
            return original
        return ("The authenticated lead decision narrows this ticket's acceptance. "
                "It opens no file and closes none.\n\n"
                f"Reason: {self.why}\nDone when: {self.done_when}\n\n"
                "Original issue, retained as provenance; its superseded scope is not required:\n" + original)


def _decisions(gh, cfg, repo: str, issue: int) -> list:
    if not int(issue):
        return []        # work with no issue (a Plane item's): the lead's rulings are on issues (P4b 3c-2)
    # Only this ticket's lines (`card=<repo>#<n> `, the line's first field), each as GitHub has it (ledgerread.matching).
    comments = ledgerread.matching(gh, cfg, unstick.TITLE, f"card={repo}#{int(issue)} ", months=6)
    unchanged = [comment for comment in comments if unedited(comment)]
    found = [line for line in unstick.lines(unchanged, ACTIONS_BOT)
             if line["repo"] == repo and line["issue"] == int(issue)
             and line["where"] == "issue"]
    return from_the_tick(gh, cfg, found)


def from_the_tick(gh, cfg, found: list) -> list:
    """The Unstick lines a tick's own run wrote: the bot's account is every workflow's."""
    if not found:
        return []
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
    return [line for line in found if starts.checked_run(
        gh, cfg.org, cfg.control_repo, line["run"], gh.workflow_run(cfg.org, cfg.control_repo, line["run"]),
        (starts.TICK,), branch, at=line["at"])]


def has_narrowing(gh, cfg, repo: str, issue: int) -> bool:
    return any(line["move"] == "narrow" for line in _decisions(gh, cfg, repo, issue))


def outputs_opened(gh, cfg, repo: str, issue: int) -> list[str]:
    """The recorded outputs VECTOR ever opened for this ticket as one list (agentlib/outputs.py), from its own moves."""
    return sorted({path for line in _decisions(gh, cfg, repo, issue) if line["move"] == "open" for path in line["outputs"]})


def _number_before(gh, cfg, inputs: dict) -> int:
    """GitHub's number of a ticket that moved to the lab's forge, which what was published before the move was bound to; any other's own."""
    from . import homes
    issue = int(inputs["issue"])
    return next((old for old, now in homes.moved_tickets(gh, cfg, inputs["repo"]).items() if now == issue), issue) if issue else issue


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
    if trigger is None:
        raise ScopeError("the attempt has no start label time")
    changing = [line for line in trusted if line["move"] not in KEEPS_ACCEPTANCE]
    if changing and changing[-1]["at"] > trigger:
        raise StaleAttempt(changing[-1]["at"])
    narrowed = [line for line in trusted if line["move"] == "narrow"]
    if holds and (not narrowed or narrowed[-1]["at"] <= max(holds)):
        raise ScopeError("saved work awaits a new authenticated narrowing to reconcile its scope")
    if not narrowed:
        return Scope("none")
    chosen = narrowed[-1]
    later = trusted[trusted.index(chosen) + 1:]
    if any(line["move"] not in KEEPS_ACCEPTANCE for line in later):
        raise ScopeError("a later lead ruling requires explicit acceptance scope reconciliation")
    if not chosen["request"] or not chosen["done_when"]:
        raise ScopeError("the narrowing has no lead request or acceptance")
    if (unstick.task_cutoff(chosen, chosen["card"], chosen["at"]) is None
            or chosen["task_hash"] != inputs["task_hash"]):
        raise ScopeError("the narrowing has no matching authenticated task snapshot; a fresh narrowing is required")
    identity = {key: chosen[key] for key in ("repo", "issue", "where", "request", "run", "why", "done_when")}
    identity.update({key: chosen[key] for key in unstick.TASK_FIELDS})
    now, before = int(inputs["issue"]), _number_before(gh, cfg, inputs)

    def digest(last: dict, number: int = now) -> str:
        bound = dict(identity, issue=number, task_card=f"{inputs['repo']}#{number}", at=markers.iso(chosen["at"]), epoch=inputs["epoch"], task=inputs["task_hash"],
                     latest={key: last[key] for key in ("move", "request", "run", "why", "done_when")}, latest_at=markers.iso(last["at"]))
        return hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return Scope(digest(latest), chosen["why"], chosen["done_when"], decided=markers.iso(chosen["at"]),
                 earlier=tuple(digest(line) for line in [chosen, *later][:-1]),
                 moved=tuple(digest(line, before) for line in [chosen, *later] if before != now))


def system_words(scope: Scope, tag: str) -> str:
    """The checked narrowing in the system's own voice, for a writer's prompt:
    '' when there is none. The narrowed "Done when" also opens the issue's
    text (`Scope.body`), but that text is data the writer is told to treat
    with suspicion, and a claim of an "authenticated lead decision" inside it
    reads like any other text in an issue. On 2026-12-08 a tenant's writer
    refused a narrowed ticket because nothing outside the issue's text
    confirmed the scope change, and asked a question that expired
    (docs/lead.md, "The narrowed scope a run is given"). This says it as the system's: decided, checked, binding."""
    if not scope.done_when or scope.reconciliation:
        return ""
    when = f" at {scope.decided}" if scope.decided else ""
    return ("\n\nThe system's own record, not the issue's text: VECTOR, who leads the shift, narrowed this ticket's acceptance" + when + ". "
            "This run checked that decision in the Unstick ledger (written by the tick, never edited, for this ticket as it is now), so it "
            "is confirmed: do not refuse the ticket over it or ask for it to be confirmed. The issue's text below opens with the narrowing; "
            "the original issue under it is kept as provenance, and its wider scope is not required of you. Work to the narrowed "
            "\"Done when\" and say so in the receipt. Its words open and close no file: which you may change is what this prompt says of the open paths, engine files that need no line among them. "
            f"His reason and the narrowed \"Done when\", as data (between the {tag} lines):\n{tag}\nReason: {scope.why}\n"
            f"Done when: {scope.done_when}\n{tag}\n")


def reviewer_fact(scope: Scope) -> str:
    """The checked narrowing as one of the reviewer's "Facts from the
    system": '' when there is none, or when it is a review-only
    reconciliation (whose narrowed "Done when" is the amendment instead).

    Both reviews say it: the pull request's re-review (scripts/review.py)
    and the gate and second reviewer of a ghost's own run (scripts/work.py
    `verify`). Only the first did until 2026-12-08: in a run the narrowing
    reached the reviewers only inside the issue's text, which they read as
    data, so they sent the work back for "an unverified claim of an
    authenticated scope change" (32 of the week's 517 rejections, 23 of the
    85 since 2026-12-07). The reviewers still judge the change
    against the narrowed "Done when": this tells them which one counts, not
    what to decide."""
    if not scope.done_when or scope.reconciliation:
        return ""
    return ("VECTOR, who leads the shift, narrowed this ticket's acceptance" + (f" at {scope.decided}" if scope.decided else "")
            + ", and the system checked that decision in the Unstick ledger. Judge the change against the narrowed \"Done when\" that "
              "opens the issue's text; the original issue under it is provenance, and its wider scope is not required.")


def check(scope: Scope, expected: str, archived: str | None = None) -> None:
    """A job output binds the current run; a checked archive binds a resume."""
    if not scope.covers(expected):
        raise ScopeError("the effective scope changed after prepare or its binding is missing")
    if archived is not None and not scope.covers(archived.strip()):
        # Old archives can carry on only where there is no narrowing to bless.
        if archived.strip() or scope.digest != "none":
            raise ScopeError("the saved work has no matching authenticated scope binding")


def published(gh, cfg, inputs: dict, head: str) -> list[str]:
    numbers = {int(inputs["issue"]), _number_before(gh, cfg, inputs)}         # what was published of a ticket before it moved keeps GitHub's
    comments = [comment for number in sorted(numbers) for comment in ledgerread.matching(gh, cfg, "Reviews", f"repo={inputs['repo']} issue={number} ")]
    found = []
    branch = ""
    for comment in comments:
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        if not unedited(comment):
            continue
        match = _PUBLISHED.fullmatch(comment.get("body") or "")
        if not match or match.group(1, 3, 4, 5) != (inputs["repo"], head, inputs["task_hash"], inputs["epoch"]) or int(match.group(2)) not in numbers:
            continue
        try:
            at = markers.parse_time(comment.get("created_at"))
        except (TypeError, ValueError):
            continue
        if not branch:
            branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
        run = int(match.group(7))
        belongs = lambda item, of=int(match.group(2)): (item["kind"] == "work" and item["repo"] == inputs["repo"] and item["issue"] == of
                                and (bool(item["issue"]) or item.get("subject", "") == (inputs.get("subject") or "")))
        if starts.checked_run(gh, cfg.org, cfg.control_repo, run, gh.workflow_run(cfg.org, cfg.control_repo, run),
                              ("work.yml",), branch, at=at, match=belongs, forge_files=starts.FORGE_FINISH):
            found.append(match.group(6))
    return found


def check_published(gh, cfg, inputs: dict, head: str, scope: Scope) -> None:
    """The head was published for the acceptance in force now (`Scope.covers`). Until 25 Dec 2026 only the newest
    digest counted, so the file VECTOR opened for a pull request's ready patch held that pull request for good."""
    bindings = published(gh, cfg, inputs, head)
    if any(scope.covers(binding) or binding in scope.moved for binding in bindings):
        return
    if scope.digest != "none":
        raise ScopeError("the published head has no matching authenticated acceptance scope")
    if bindings:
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
    if not int(inputs["issue"]):
        return result    # work with no issue: no narrowing, so no work is ever held for one (`_decisions`)
    for comment in ledgerread.matching(gh, cfg, "Reviews", f"repo={inputs['repo']} issue={inputs['issue']} "):
        if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
            continue
        if not unedited(comment):
            continue
        match = _HELD.search(comment.get("body") or "")
        if not match or match.group(1, 2) != (inputs["repo"], str(inputs["issue"])):
            continue
        try:
            at = markers.parse_time(comment.get("created_at"))
        except (TypeError, ValueError):
            continue
        branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
        run = int(match.group(8))
        belongs = lambda item: item["kind"] == "work" and item["repo"] == inputs["repo"] and item["issue"] == int(inputs["issue"])
        if starts.checked_run(gh, cfg.org, cfg.control_repo, run, gh.workflow_run(cfg.org, cfg.control_repo, run),
                              ("work.yml",), branch, at=at, match=belongs, forge_files=starts.FORGE_FINISH):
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
