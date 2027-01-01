"""A forge-shipped pull request's proof: the lab merge queue's comment, as its App, that the commit it opened
on GitHub is exactly the change the reviewer approved on the lab forge (mergequeue/merge_queue.py `ship_proof`,
`Lane.same_change`; docs/merge-queue.md, "The lab forge's lane").

The engine queues such a pull request by the very rule it queues its own by (planner `handle_pull`), reading
the Reviews ledger's verdicts at the lab head the proof names, not at the commit on GitHub. So the proof is
worth what the App's credential is worth: only the lab merge queue holds it, in the lab, and no job a model runs
in can reach it (docs/security.md). Nothing here reads the forge, nor any review on it.
"""
from __future__ import annotations

import json
import re

from . import markers, mergequeue

PROOF_RE = re.compile(r"\A<!-- forge-ship-proof (\{[^\n]*?\}) -->")
_SHA = re.compile(r"[0-9a-f]{40}")
FIELDS = ("base", "forge", "head", "issue", "sha")


def parse(body: str) -> dict | None:
    """The proof at the start of a comment, or None: exactly its fields, each of its shape."""
    found = PROOF_RE.match(body or "")
    if not found:
        return None
    try:
        data = json.loads(found.group(1))
    except ValueError:
        return None
    if not isinstance(data, dict) or tuple(sorted(data)) != FIELDS:
        return None
    if not all(isinstance(data[k], str) and _SHA.fullmatch(data[k]) for k in ("base", "head", "sha")):
        return None
    if not all(isinstance(data[k], int) and not isinstance(data[k], bool) and data[k] > 0 for k in ("forge", "issue")):
        return None
    return data


def proof_comments(comments: list, app: str) -> list:
    """The App's proof comments among a pull request's comments (their edits are read with `edited_comments`)."""
    return [c for c in comments if (c.get("user") or {}).get("login") == app and PROOF_RE.match(c.get("body") or "")]


def sent_back(gh, cfg, repo: str, issue: int) -> tuple[dict, str] | None:
    """(the pull request, the engine's word) when this ticket's approved change was shipped by the lab merge queue and the
    engine sent it back: the ticket's newest such pull request, closed unmerged, with the queue's own proof that its commit
    is the approved change and the engine's own unedited word. None when nothing came back."""
    app = mergequeue.app(cfg)
    if not app:
        return None
    ended = [p for p in gh.pulls_for_branch(cfg.org, repo, markers.branch_for(issue), state="closed")
             if (p.get("user") or {}).get("login") == app and mergequeue.lab_shipped(p)]
    last = max(ended, key=lambda p: int(p["number"]), default=None)
    if last is None or last.get("merged_at"):
        return None
    comments = gh.comments(cfg.org, repo, int(last["number"]))
    edited = gh.edited_comments([c.get("node_id") for c in comments if str(c.get("body") or "").startswith(("<!-- forge-ship-proof ", "<!-- forge-shipped-back "))])
    said = mergequeue.hand_back(comments, cfg.bot_login, edited)
    proof, _why = proof_for(comments, app, str((last.get("head") or {}).get("sha") or ""), int(issue), edited)
    return (last, said) if said and proof is not None else None


def proof_for(comments: list, app: str, sha: str, issue: int, edited: set | None = None) -> tuple[dict | None, str]:
    """(the proof that the pull request's head `sha` is the reviewed lab head's change, '') or (None, why).

    Only the App's comments count, and any of its proof comments that was edited, or that names this lab head
    with another commit, or this commit with another lab head, refuses them all: one head, one commit. `edited`:
    the node ids GitHub says were ever edited (github.py `edited_comments`); None when that was not read, which
    proves nothing."""
    if not app:
        return None, "no merge queue App is configured (business.yml `merge_queue.app`)"
    mine = proof_comments(comments, app)
    if edited is None:
        return None, "whether the merge queue's proof was edited could not be read"
    # Never edited at all: GitHub's own record of edits, and the times as well (a REST time is to the second).
    if any(not c.get("node_id") or c["node_id"] in edited or c.get("updated_at") not in (None, c.get("created_at")) for c in mine):
        return None, "a proof comment of the merge queue's was edited"
    proofs = [parse(c.get("body") or "") for c in mine]
    if any(p is None for p in proofs):
        return None, "a proof comment of the merge queue's is out of shape"
    here = [p for p in proofs if p["sha"] == sha]
    if not here:
        return None, f"the merge queue has not shown that {sha[:12]} is the reviewed change"
    heads = {p["head"] for p in here}
    if len(heads) != 1 or any(p["head"] in heads and p["sha"] != sha for p in proofs):
        return None, "the merge queue's proofs name one lab head with two commits, or one commit with two lab heads"
    proof = here[-1]
    if proof["issue"] != issue or any((p["base"], p["forge"], p["issue"]) != (proof["base"], proof["forge"], proof["issue"]) for p in here):
        return None, "the merge queue's proof names another issue, or two bases"
    return proof, ""


def reviewed_against(gh, org: str, repo: str, branch: str, proof_base: str, verdict_base: str, seen: dict | None = None) -> bool:
    """Is a verdict on the proof's lab head, whose diff was made against `verdict_base` (the Reviews ledger's
    `base`: the default branch's tip when the reviewer looked), a review of exactly the change the proof shows?

    The proof's base is where the lab head left the default branch: its one merge base with it (the lane's
    `same_change`). A reviewer's diff is the head against its merge base with `verdict_base`. So the two are the same
    change when `verdict_base` is the proof's base, or a later commit of `branch` with the proof's base among its
    ancestors: every commit both the head and `verdict_base` have is one the head and `branch` have, so an ancestor
    of the proof's base, which both have. (A lab head is the forge's own commit, which GitHub's `branch` never
    holds.) 2026-12-23: 13 approved, green changes went back to their ghosts because the default branch had moved
    between where each lab head began and its review. Any other base, one not on `branch` or not after the proof's,
    is no review of this change. GitHub's comparison answers; an error is raised to the caller, never a no.
    `seen` keeps the answers of one read."""
    if verdict_base == proof_base:
        return True
    if not (_SHA.fullmatch(verdict_base or "") and _SHA.fullmatch(proof_base or "") and branch):
        return False
    key = (repo, branch, proof_base, verdict_base)
    if seen is not None and key in seen:
        return seen[key]
    found = (gh.compare_status(org, repo, proof_base, verdict_base) == "ahead"
             and gh.compare_status(org, repo, verdict_base, branch) in ("ahead", "identical"))
    if seen is not None:
        seen[key] = found
    return found
