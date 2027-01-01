"""The coordinator's merge queue, as the engine sees it (docs/how-it-works.md,
"The merge queue").

The business's GitHub plan may give private repositories no merge
queue (GitHub Free gives none), so the coordinator runs one (its gate's merge_queue.py): a pull request
is queued with the label `merge-queue` and an `enqueue` record (a hidden line in
a comment) naming the head commit it was queued at; the queue tests it merged
onto the default branch with the entries ahead of it, on a
`merge-queue/<base>/pr-<N>` branch, and squash-merges it, pinned to that commit,
only when every check there is green. An entry that fails, conflicts or whose
head moves is taken out with a `dequeued` record that says why.

For a repository whose projects.yml entry says `merge_queue: true`, the
engine's merge is an enqueue (scripts/act.py), a queued pull request is merging
(the planner waits on it), and one the queue took out at its current head goes
back to its writer like a red check, never into the queue again (`taken_out`).
The queue writes its records as its own App (business.yml `merge_queue.app`).

The record is JSON inside an HTML comment, with < and > escaped, so no value
can end the comment early. Standard library only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

__all__ = ["LABEL", "PERSON_REASONS", "record", "records", "enqueue_comment", "queued_at", "dequeued_reason", "for_a_person",
           "TakenOut", "taken_out", "unbelieved", "latest_red", "hold", "times_queued", "LAB_LABEL", "SHIPPED_LABEL", "lab_shipped", "lab_link", "hand_back", "lane_made"]

LABEL = "merge-queue"
# The lab forge's lane (F4; docs/merge-queue.md, "The lab forge's lane"): the
# issue's label while its approved change waits in the lab (scripts/work.py
# finish writes it with its record), and the label of the one GitHub pull
# request the lab merge queue opened for it and lands itself.
LAB_LABEL = "agent-lab-pr"
SHIPPED_LABEL = "forge-shipped"
_SHIP_MARK = re.compile(r"<!-- forge-ship \{")
_LAB_LINK = re.compile(r"^Lab PR: (https?://[^\s]{1,300})$", re.M)


def app(cfg) -> str:
    """The merge queue App's login (business.yml `merge_queue.app`): the opener of every forge-shipped pull request,
    and the only author of its proof (agentlib/labgate.py). '' when none is configured: then none is queued."""
    return str(getattr(cfg, "merge_queue_app", "") or "")


def back_comment(why: str, person: bool) -> str:
    """The engine's word on a forge-shipped pull request it hands back (planner `lab_back`): the lab merge queue
    reads it (merge_queue.py `stopped_by_hand`) and frees the issue for a new attempt, or for a person."""
    return (f"<!-- forge-shipped-back person={'yes' if person else 'no'} -->\n"
            f"Not merged as it is: {why}. "
            + ("It went back to its ghost once already, so a person decides what happens next." if person else
               "It goes back to its ghost: the next attempt carries this change on from today's default branch, and it is reviewed again."))


def hand_back(comments: list, engine: str, edited: set) -> str:
    """What the engine, `engine` (its bot login), last said when it sent this pull request back (`back_comment`), or ''
    when it never did, or that word was edited. `edited`: the node ids GitHub says were ever edited."""
    said = [c for c in comments if (c.get("user") or {}).get("login") == engine and str(c.get("body") or "").startswith("<!-- forge-shipped-back person=")]
    last = said[-1] if said else {}
    if not last.get("node_id") or last["node_id"] in edited or last.get("updated_at") not in (None, last.get("created_at")):
        return ""
    return str(last.get("body") or "")


def lane_made(commit: dict, engine: str) -> bool:
    """Is this commit, as GitHub gives it, one the lab merge queue made of a ghost's change to ship it (merge_queue.py
    `make_commit`)? The ghost's bot `engine` is its author still, and the queue its committer: so no later attempt can hand
    it over as its own work (work.py `check_bundle`)."""
    return (commit.get("author") or {}).get("login") == engine and ((commit.get("commit") or {}).get("committer") or {}).get("name") == FORGE_LANE_NAME


GREEN_BACK = "Not merged as it is: all checks green"     # how `back_comment` begins when only the approval was missing


def green_back(comments: list, engine: str, edited: set) -> bool:
    """Did the engine, `engine` (its bot login), send this pull request back to its ghost only for want of an approval
    it could take, all checks green: its last unedited hand-back (`back_comment`, person=no, GREEN_BACK)? `edited`:
    the node ids GitHub says were ever edited. Before 2026-12-23 the engine sent 14 approved, green changes back so,
    where it now reviews the pull request's own head afresh (planner `fresh_lab_review`)."""
    return hand_back(comments, engine, edited).startswith("<!-- forge-shipped-back person=no -->\n" + GREEN_BACK)


def lab_shipped(pull: dict) -> bool:
    """Is this the lab merge queue's pull request for a ghost's change: its
    label, opened by an App (never a person's), and its record in the body
    when the read has the body (the batched branch reads have none)?"""
    names = {str(label.get("name") or "") for label in pull.get("labels") or [] if isinstance(label, dict)}
    login = str(((pull.get("user") or {}).get("login")) or "")
    return (SHIPPED_LABEL in names and login.endswith("[bot]")
            and ("body" not in pull or bool(_SHIP_MARK.search(str(pull.get("body") or "")))))


FORGE_LANE = "forge-queue[bot]"
_FORGE_MARK = re.compile(r"<!-- forge-main (\{[^<>\n]*\}) -->\Z")


def forge_note(comment: dict) -> tuple[str, str] | None:
    """(the head it closed, why) when this comment, as `issue_trust` gives one, is the lane's note that it closed a pull request
    which can't land (docs/forge-main.md). Only the lane's own words, which nobody else edited: its account is
    `forge-queue[bot]` in business.yml `sessions.forge.people`."""
    lane = FORGE_LANE.removesuffix("[bot]")
    own = comment.get("author") == lane and all(editor == lane for editor in comment.get("editors") or ())
    found = _FORGE_MARK.search(str(comment.get("body") or "").rstrip()) if own else None
    try:
        said = json.loads(found.group(1)) if found else {}
    except ValueError:
        return None
    if said.get("op") != "closed" or not said.get("head"):
        return None
    return str(said["head"]), str(said.get("why") or "it said no reason")[:300]


FORGE_LANE_NAME, LANDS_WITHIN = "merge queue", timedelta(minutes=15)       # who made its commits (forge_main.py COMMITTER)


def forge_lands_now(pull: dict, commit: dict, repo: str, now: datetime) -> bool:
    """Has the forge's lane just put its tested commit on this pull request's branch (mergequeue/forge_main.py `land`), to
    merge it in the minute after? Then its head has no verdict and needs none: the change was approved at the commit named in
    it. Anyone can write these words into a commit, so they only ever put a review off, and never for longer than LANDS_WITHIN
    after the pull request last changed: a landing that ended halfway is reviewed like any other head."""
    said = commit.get("commit") or {}
    lines = str(said.get("message") or "").splitlines()
    if (said.get("committer") or {}).get("name") != FORGE_LANE_NAME or f"Lab-PR: forge:{repo}!{pull.get('number')}" not in lines:
        return False
    try:
        changed = datetime.fromisoformat(str(pull.get("updated_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return changed.tzinfo is not None and now - changed <= LANDS_WITHIN


def forge_closed(gh, org: str, repo: str, number: int) -> tuple[str, str] | None:
    """`forge_note` of a closed pull request on the forge, when the lane was the last to close it. Its head isn't held against the
    pull request's: Forgejo gives a closed one the head its branch has now, and the next attempt pushes there (15.0.13)."""
    turns = [event for event in gh.issue_events(org, repo, number) if event.get("event") in ("closed", "reopened")]
    if not turns or turns[-1]["event"] != "closed" or ((turns[-1].get("actor") or {}).get("login")) != FORGE_LANE:
        return None
    return next((note for note in map(forge_note, reversed(gh.issue_trust(org, repo, number)["comments"])) if note), None)


def lab_link(pull: dict) -> str:
    """The lab PR's page a lab-shipped pull request names (private
    repositories), or ''."""
    found = _LAB_LINK.search(str(pull.get("body") or ""))
    return found.group(1) if found else ""
_MARK = re.compile(r"<!-- merge-queue (\{.*?\}) -->")
OPS = ("enqueue", "dequeued")


# The queue's refusals that no fix run can answer, as the start of a `dequeued`
# record's reason: the coordinator's merge_queue.py writes them (`Queue.refusal`,
# its engine entries' rules; `dequeue` puts the reason in the record). Keep these
# in step with its wording. A red check or a conflict there is not one of them:
# that goes back to the writer.
PERSON_REASONS = (
    "the engine may not merge it in the control repository:",   # a workflow, a file that instructs agents, a closed or gated path, or files it could not read whole (control#1216)
    "the engine queued a gated-path pull request",               # "..., which a person merges"
    "it was labelled stuck",
    "held for a person:",                                        # the hold, on it or on its issue (docs/security.md, "A hold on a merge")
)


def for_a_person(reason: str) -> bool:
    """Is this dequeue reason one of the queue's refusals a person answers
    (PERSON_REASONS, by its start), not a red check or a conflict?"""
    lowered = str(reason or "").strip().lower()
    return any(lowered.startswith(prefix.lower()) for prefix in PERSON_REASONS)


def record(op: str, **fields) -> str:
    """The hidden line for one record."""
    if op not in OPS:
        raise ValueError(f"unknown merge queue record: {op}")
    text = json.dumps({"op": op, **fields}, sort_keys=True, separators=(",", ":"))
    return "<!-- merge-queue " + text.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def records(body: str) -> list[dict]:
    """Every well-formed record in a comment's body, in order."""
    found = []
    for match in _MARK.finditer(body or ""):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("op") in OPS and isinstance(data.get("sha"), str):
            found.append(data)
    return found


def enqueue_comment(sha: str, issue: int, number: int, title: str, message: str, work: int = 0, *,
                    task_hash: str = "", epoch: str = "0", scope_digest: str = "", subject: str = "", approvals=(), writers=()) -> str:
    """The engine's enqueue: the record, with the squash commit's title and
    message (the engine's own words, never the agent's commits), and a line
    for people. `subject`: a Plane item's pull request with no issue (issue
    0, `plane:<REF>`; P4b 3c-8), in the record beside it. `approvals`: the
    ledger comments with the two approvals of a change to a gated path, where
    the queue starts its own reading of them (agentlib/approvals.py), and
    `writers` every family that wrote it, which no approval may be of."""
    if subject and (int(issue) or not re.fullmatch(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", subject)):
        raise ValueError("an enqueue names a subject only for an item's pull request, with no issue")
    binding = {}
    if scope_digest:
        if (not re.fullmatch(r"[0-9a-f]{32}", task_hash) or not re.fullmatch(r"0|[0-9]{8}T[0-9]{6}Z", epoch)
                or not re.fullmatch(r"none|[0-9a-f]{64}", scope_digest)):
            raise ValueError("invalid queued approval scope")
        binding = {"task": task_hash, "epoch": epoch, "scope": scope_digest}
    line = record("enqueue", sha=sha, by="tick", issue=int(issue), work=int(work or 0), title=title, message=message, **binding,
                  **({"subject": subject} if subject else {}), **({"approvals": [int(i) for i in approvals], "writers": sorted(str(w) for w in writers)} if approvals else {}))
    return (f"{line}\nAdded to the merge queue at `{sha[:12]}`, approved with low risk and green. The queue tests it on top of the default "
            f"branch and the pull requests ahead of it, and squash-merges it when every check there is green. A new push takes it out.")


def _ordered(comments: list[dict], trusted: frozenset[str]) -> list[tuple[str, dict]]:
    """Authenticated records, ordered by GitHub's comment metadata."""
    logins = {login.casefold() for login in trusted if login}
    out = []
    for comment in sorted(comments or [], key=lambda c: (c.get("created_at") or "", c.get("id") or 0)):
        author = ((comment.get("user") or {}).get("login") or "").casefold()
        if author not in logins:
            continue
        for rec in records(comment.get("body") or ""):
            out.append((author, rec))
    return out


# A dequeue for the head's own failed checks on its queue commit, by the start of its reason.
RED_REASON = "checks failed"
# Dequeues that say nothing against the head: it is queued again when it may be, as any approved one.
AGAIN_REASONS = ("it was turned back into a draft", "its base is ", "its head moved", "no checks ran on its queue commit", "github refused the merge:",
                 "it was dequeued after its last enqueue record", "it carries the merge-queue label but no enqueue record", "dry run:")
# A comment up to this long before its author took the label off says why.
HOLD_WORDS_BEFORE = timedelta(minutes=10)
_COMMIT_LINK = re.compile(r"/commit/([0-9a-f]{40})/checks")


@dataclass(frozen=True)
class TakenOut:
    """What the queue's records of one head ask of the planner (`taken_out`)."""
    kind: str = ""                # '' nothing; red, conflict (its writer's); person; main (it waits: main fails the same, or may)
    reason: str = ""
    record: dict = field(default_factory=dict)
    queued: bool = False          # its newest record is a queueing: without the label, someone or something took it off


def _of_head(comments: list[dict], sha: str, trusted: frozenset[str]) -> list[tuple[str, dict]]:
    """The authenticated records of `sha`, from its first queueing on."""
    found = [(author, rec) for author, rec in _ordered(comments, trusted) if rec.get("sha") == sha]
    first = next((n for n, (_a, rec) in enumerate(found) if rec["op"] == "enqueue"), len(found))
    return found[first:]


def _red(rec: dict) -> bool:
    return rec["op"] == "dequeued" and str(rec.get("reason") or "").lower().startswith(RED_REASON)


def _failed(rec: dict) -> bool:
    """Did a check of it fail, rather than never start, be cancelled or run out of time (`name=CONCLUSION`, as the reason lists them)?"""
    ends = re.findall(r"=([A-Z_]+)\b", str(rec.get("reason") or "").split(" \u2014 ")[0])
    return not ends or bool({"FAILURE", "ERROR"} & set(ends))


def _on_main(rec: dict, judge) -> bool | None:
    """Whether the default branch's commit it was tested on fails the same
    tests: what the queue knew then, else what that commit's own checks say
    now (`judge(commit, tests)`), None while they still run."""
    if isinstance(rec.get("on_main"), bool):
        return rec["on_main"]
    main, tests = rec.get("main"), rec.get("tests")
    if not isinstance(main, str) or not re.fullmatch(r"[0-9a-f]{40}", main) or not isinstance(tests, list) or not tests:
        return False
    return judge(main, {str(test) for test in tests})


def taken_out(comments: list[dict], sha: str, trusted: frozenset[str], bot_login: str, tip=lambda: "", judge=lambda main, tests: False) -> TakenOut:
    """Whether this very head may be queued again, by the queue's records.

    A head its own checks failed on its queue commit is never queued again:
    it is its writer's (`red`), also when something queued it once more since
    (control#3770 was queued again nine times at one head on 2026-12-17, and
    what was behind it was red with it). One exception, once: the same tests
    failed on the default branch's own commit then (`_on_main`), and that
    branch has moved since (`tip`, read only for this); until both are known
    the head waits (`main`). control#3602 was one: it merged at the same commit
    once main was mended. A check that never started, was cancelled or ran out
    of time is no failure of the head's the first time (control#3840); the
    second time it is its writer's. A person who queues it again is answered
    as before: theirs to do."""
    found = _of_head(comments, sha, trusted)
    if not found:
        return TakenOut()
    author, last = found[-1]
    reds = [rec for _a, rec in found if _red(rec)]
    theirs = last["op"] == "enqueue" and author != bot_login.casefold()
    failed = [rec for rec in reds if _failed(rec)]
    if not theirs and (failed or len(reds) > 1):
        main = _on_main(failed[0], judge) if len(failed) == 1 else False
        if main is False:
            return TakenOut("red", str(reds[-1]["reason"]), reds[-1])
        if main is None or (last is failed[0] and (tip() or failed[0].get("main")) == failed[0].get("main")):
            return TakenOut("main", str(failed[0]["reason"]), failed[0])
    if last["op"] == "enqueue":
        return TakenOut(queued=True)
    reason = str(last.get("reason") or "no reason given")
    if for_a_person(reason):
        return TakenOut("person", reason, last)
    if _red(last) or reason.lower().startswith(AGAIN_REASONS):
        return TakenOut()
    return TakenOut("conflict" if "conflict" in reason.lower() else "red", reason, last)


def latest_red(comments: list[dict], sha: str, trusted: frozenset[str]) -> dict | None:
    """The newest record that this head's own checks failed on its queue
    commit, with that commit as `queue` (an older record names it in its
    link), for the run that fixes it."""
    reds = [rec for _a, rec in _of_head(comments, sha, trusted) if _red(rec)]
    if not reds:
        return None
    queue = reds[-1].get("queue")
    link = _COMMIT_LINK.search(str(reds[-1].get("reason") or ""))
    return {**reds[-1], "queue": queue if isinstance(queue, str) and re.fullmatch(r"[0-9a-f]{40}", queue) else link.group(1) if link else ""}


def unbelieved(comments: list[dict], sha: str, trusted: frozenset[str]) -> str:
    """The App, not among `trusted`, that says it took this head out of the
    queue, or '': the queue's own, most likely, which business.yml does not
    name yet (`merge_queue.app`)."""
    logins = {login.casefold() for login in trusted if login}
    for comment in comments or []:
        who = str((comment.get("user") or {}).get("login") or "")
        if who.endswith("[bot]") and who.casefold() not in logins and any(r["op"] == "dequeued" and r["sha"] == sha for r in records(comment.get("body") or "")):
            return who
    return ""


def _when(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def hold(comments: list[dict], events: list[dict], sha: str, trusted: frozenset[str], bot_login: str) -> tuple[str, str] | None:
    """(who, what they said) when someone took this queued head's label off by
    hand and said why in a comment, or None. Taking a label off needs a role
    in the repository, so any person's or builder's counts, never an App's.
    It holds at this head until someone puts the label back."""
    logins = {login.casefold() for login in trusted if login}
    queued = [c for c in comments or [] if ((c.get("user") or {}).get("login") or "").casefold() in logins
              and any(rec["op"] == "enqueue" and rec["sha"] == sha for rec in records(c.get("body") or ""))]
    ours = sorted((e for e in events or [] if e.get("event") in ("labeled", "unlabeled") and (e.get("label") or {}).get("name") == LABEL and _when(e.get("created_at"))),
                  key=lambda e: _when(e["created_at"]))
    if not queued or not ours or ours[-1]["event"] != "unlabeled":
        return None
    who, at = str((ours[-1].get("actor") or {}).get("login") or ""), _when(ours[-1]["created_at"])
    since = max((t for t in (_when(c.get("created_at")) for c in queued) if t), default=None)
    if not who or who.endswith("[bot]") or who.casefold() == bot_login.casefold() or (since and at < since):
        return None
    for comment in comments or []:
        when, body = _when(comment.get("created_at")), str(comment.get("body") or "")
        if (comment.get("user") or {}).get("login") == who and when and when >= at - HOLD_WORDS_BEFORE and not records(body) and body.strip():
            return who, " ".join(body.split())
    return None


def times_queued(comments: list[dict], sha: str, trusted: frozenset[str]) -> tuple[int, str]:
    """(how often this head was queued, why the queue last took it out), for the shift doctor's `queued_again`."""
    found = [rec for _a, rec in _of_head(comments, sha, trusted)]
    return (sum(rec["op"] == "enqueue" for rec in found),
            next((str(rec.get("reason") or "") for rec in reversed(found) if rec["op"] == "dequeued"), ""))


def queued_at(comments: list[dict], sha: str, bot_login: str, allowed_actors: frozenset[str] = frozenset()) -> dict | None:
    """The bot's enqueue for `sha`, unless a trusted record superseded it.
    Configured people may operate the coordinator; other commenters cannot clear it."""
    latest = None
    for author, rec in _ordered(comments, frozenset({bot_login, *allowed_actors})):
        if rec.get("sha") != sha:
            continue
        latest = rec if rec["op"] == "enqueue" and author == bot_login.casefold() else None
    return latest


def dequeued_reason(comments: list[dict], sha: str, trusted: frozenset[str]) -> str:
    """The latest authenticated queue failure after a trusted enqueue of `sha`."""
    reason, enqueued = "", False
    for _, rec in _ordered(comments, trusted):
        if rec.get("sha") != sha:
            continue
        if rec["op"] == "enqueue":
            enqueued, reason = True, ""
        elif enqueued:
            reason = str(rec.get("reason") or "no reason given")
    return reason
