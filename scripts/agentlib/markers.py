"""The small text conventions the system uses to remember things.

The planner keeps no database. Its memory is on GitHub: labels, hidden
markers in comments, the names of workflow runs, and two issues in the
control repo (`Accounts`, `Reviews`). This module is the only place that
writes or reads those shapes.

Trust rule, applied by the callers: a marker counts only when its comment was
written by the expected author. Fix-attempt markers on a pull request must be
by the bot. Review verdicts are read from the `Reviews` issue in the control
repo and must be by github-actions[bot]: an agent holds a token for its target
repository, so anything in the target repository can be forged by an agent,
and nothing in the control repo can.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from . import contractsource, controlpaths, failcause

# The model families that write (docs/how-it-works.md, "Which model writes"):
# the one list every dispatch, start line and reader takes them from, so a
# family added later is carried everywhere or nowhere. Claude is the default
# and is written as nothing.
FAMILIES = ("claude", "gpt", "lab")
OTHER_WRITERS = tuple(f for f in FAMILIES if f != "claude")

BRANCH_RE = re.compile(r"^agent/issue-([1-9][0-9]{0,8})$")
# The work's identity in the tracker, when it starts from a Plane item itself
# (docs/plane.md, "Starting from the item"; agentlib/planeitem.py `subject`):
# `plane:<REF>`. On a run line as `subject=`, and its branch `agent/<REF>`.
# Keyed by the item, never by the forge. Nothing writes one yet (P4b 3c-1).
SUBJECT_RE = re.compile(r"plane:([A-Z0-9]{1,12}-[1-9][0-9]{0,8})")
SUBJECT_BRANCH_RE = re.compile(r"^agent/([A-Z0-9]{1,12}-[1-9][0-9]{0,8})$")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# A verdict on work with no issue (a Plane item's, P4b 3c-2) names its subject: `subject=plane:<REF>`.
_REVIEW = re.compile(r"\A<!-- agent-review((?: [a-z]+=[A-Za-z0-9._-]+| subject=plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8})+) -->")
_TICKET = re.compile(r"<!-- agent-ticket repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) -->")
_STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
_ACCOUNT = re.compile(
    rf"^account ([0-9]{{1,3}}) limited at ({_STAMP}) by (work|schedule|review) ([A-Za-z0-9._#-]{{1,120}}) run=([0-9]{{1,15}})(?: until=({_STAMP}))?\s*$", re.M
)
_USAGE = re.compile(
    rf"^account ([0-9]{{1,3}}) usage window=([a-z_]{{1,40}}) utilization=([0-9]{{1,2}}(?:\.[0-9]{{1,4}})?) resets=({_STAMP}) run=([0-9]{{1,15}})\s*$", re.M
)
_SHA = re.compile(r"^[0-9a-f]{40}$")
# A ghost of the identity index (agentlib/ghosts.py), on a start line.
GHOST_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
GHOST_ASSIGNED_BY = ("pin", "role", "registry", "rotation", "handoff")
# The end of a ledger line's second row, as agentlib/verdict.py writes it.
_ENGINE = re.compile(r"\(engine ([a-z]{1,16})\)\s*$")
NO_SHA = "0" * 40  # a verdict about commits that could not even be read
_NAME = r"[A-Za-z0-9._-]{1,100}"
# A run of a Plane item with no issue (P4b 3c-2) names its subject after `#0`.
_WORK_RUN = re.compile(rf"^work ({_NAME})#([0-9]{{1,9}})(?: (plane:[A-Z0-9]{{1,12}}-[1-9][0-9]{{0,8}}))? (new|fix) a([0-9]{{1,3}})$")
_REVIEW_RUN = re.compile(rf"^review ({_NAME})#([0-9]{{1,9}}) ([0-9a-f]{{40}})$")
# A run an event started (agentlib/schedevents.py) says so: ` (event)`.
_SCHEDULE_RUN = re.compile(r"^schedule ([a-z0-9][a-z0-9-]{0,48})( \(event\))?( \(late\))?$")
_DESK_RUN = re.compile(r"^desk (20[0-9]{2}-[0-9]{2}-[0-9]{2}|today)$")

ACCOUNTS_BODY = (
    "Claude accounts: when they hit their usage limit, and how much of their usage a run left. One comment per run, written by a workflow:\n\n"
    "    account <i> limited at <UTC time> by <work repo#issue | schedule id | review repo#pr> run=<id> [until=<UTC time>]\n"
    "    account <i> usage window=<window> utilization=<fraction used> resets=<UTC time> run=<id>\n\n"
    "The planner skips a limited account until the reset the limit named (`until`), or for a few hours after its latest line "
    "here when none was named (business.yml, `account_cooldown_hours`), and prefers the account with the most room left. "
    "Do not edit; to clear an account early, delete its latest comment."
)

VERDICTS = ("approve", "request_changes", "unavailable")
RISKS = ("low", "medium", "high", "unknown")


@functools.lru_cache(maxsize=1 << 16)
def parse_time(value: str) -> datetime:
    """An API timestamp (`2026-11-27T18:00:00Z`) as an aware UTC datetime.
    Kept once a value (a datetime does not change): a Plan asked this of the
    same few thousand timestamps about 19 million times, most of its compute
    (2026-12-19 profile). A value that does not parse raises, as
    before, and is not kept."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def branch_for(issue: int) -> str:
    return f"agent/issue-{int(issue)}"


def branch_for_subject(subject: str) -> str:
    """The branch of work keyed by a subject (`plane:ACME-12` -> `agent/ACME-12`)."""
    match = SUBJECT_RE.fullmatch(subject or "")
    if match is None:
        raise ValueError("a subject is plane:<REF>")
    return f"agent/{match.group(1)}"


def subject_from_branch(ref: str) -> str:
    """The subject an `agent/<REF>` branch is the work of, or ''."""
    match = SUBJECT_BRANCH_RE.match(ref or "")
    return f"plane:{match.group(1)}" if match else ""


def work_key(entry: dict) -> tuple:
    """What a run line is the work of: ("subject", `plane:<REF>`) for a line
    with no issue (`issue=0`) and a subject, else (repository, issue), as
    every reader keys it today."""
    if not entry.get("issue") and entry.get("subject"):
        return ("subject", entry["subject"])
    return (entry.get("repo", ""), int(entry.get("issue") or 0))


def issue_from_branch(ref: str) -> int | None:
    match = BRANCH_RE.match(ref or "")
    return int(match.group(1)) if match else None


# -------------------------------------------------------------- review verdicts

# Between these two moments review.yml did not fetch the ledgers its reviews ask who vouched for a ticket, and every such
# review failed before a model was asked (control#5858 to #6122, 18:26:43 UTC, and the minutes a run begun before that may take).
REVIEWS_LOST = (datetime(2026, 12, 23, 21, 56, tzinfo=timezone.utc), datetime(2026, 12, 24, 18, 45, tzinfo=timezone.utc))


def lost_review(entry) -> bool:
    """A review that failed for that fault: it says `engine` and names neither a base nor a model. It counts as no try, so
    what it failed on gets its reviews now."""
    return (entry.verdict == "unavailable" and entry.error == "engine" and not entry.base and not entry.model
            and entry.at is not None and REVIEWS_LOST[0] <= entry.at < REVIEWS_LOST[1])


class ReviewEntry:
    """One line of the `Reviews` ledger: a verdict for one commit of the work
    on one issue. `base` is the default branch's tip the reviewer's diff was
    made against; an approval stops counting when that tip moves."""

    def __init__(self, repo, issue, sha, verdict, risk, error="", reasons=None, at=None, base="", run=0, engine="", round_=0, model="", by="", tokens=None,
                 records=None):
        self.repo, self.issue, self.sha = repo, int(issue), sha
        # The work's subject (`plane:<REF>`) of a verdict on work with no issue (issue 0); '' otherwise.
        self.subject = ""
        self.verdict, self.risk, self.error = verdict, risk, error
        self.reasons = list(reasons or [])
        self.at = at
        self.base = base
        self.run = run
        # Who gave the verdict (`gate`, `second`, `checks`, `none`), from the
        # line's second row; '' when it does not say. For display only.
        self.engine = engine
        # The gate's model, when the line names it ('' on older lines).
        self.model = model
        self.gate_model = ""
        self.review_context = ""
        # What two approvals are counted from (agentlib/approvals.py): the family that wrote the change, as the
        # reviewers' run was told ('' on older lines); whether the gate's approval beside a fresh second review was
        # the gate's own words, not a rule's; and the comment the line is in.
        self.writer = ""
        self.gate_own = False
        self.comment = 0
        # The fix round of its work run the verdict was given in (1 for
        # the first review; 0 when the line does not say). For display.
        self.round = round_
        # `round_rule` when the round rule turned the reviewer's request for
        # changes into this approval; '' otherwise.
        self.by = by
        # The tokens the gate's answers took ({input, output, cached}, from
        # the line's fields; {} on older lines and verdicts no gate gave).
        self.tokens = dict(tokens or {})
        # How many decision records the gate was shown (`records=`);
        # None when the line does not say (before routing).
        self.records = records
        # The version of what the reviewer was shown (REVIEW_INPUTS_VERSION; `inputs=`).
        self.inputs = 1
        # The tick run that wrote this line for the review run `run`, which
        # finished the verdict and could not write it for GitHub's rate
        # limit (`posted=`; agentlib/keptverdict.py); 0 for a line the
        # reviewing run wrote itself.
        self.posted = 0
        self.scope_digest = ""
        # How many reviews by GPT it was given on under the rule that ends on 31 December 2026 (controlpaths.py `gpt_alone_said`).
        self.alone = 0

    @property
    def mergeable(self) -> bool:
        return self.verdict == "approve" and self.risk == "low"


COVERAGE_FIELDS = ("reviewed", "omitted", "changed", "complete")
# `chars` and `prefix`: the gate prompt's characters and how
# many of them are its stable, cacheable prefix; on every gate's line, also
# when the gateway gives no usage.
REVIEW_TOKEN_FIELDS = ("input", "output", "cached", "chars", "prefix")


# The version of what a reviewer is shown: raised by the change
# that fixes it (the prompt's own text, a fact the system adds, the receipt as
# shown). A verdict given under an older version on commits that have not
# moved gets one more review instead of counting toward stuck (planner
# `stale_inputs`). A ledger line without `inputs=` is version 1.
REVIEW_INPUTS_VERSION = 1


def review_marker(verdict: str, risk: str, sha: str, repo: str | None = None, issue: int | None = None, error: str = "", base: str = "", run: int = 0,
                  coverage: dict | None = None, round_: int = 0, model: str = "", by: str = "", records: int | None = None,
                  tokens: dict | None = None, inputs: int | None = None, *, scope_digest: str = "", subject: str = "") -> str:
    """The hidden first line of a verdict comment.

    On the pull request (for people): `verdict risk sha`. In the control
    repo's ledger (what the planner trusts): the same with `repo`, `issue`
    and the `base` commit, and what the reviewer said it covered
    (`reviewed`, `omitted`, `changed` counts and `complete=yes|no`; agentlib/
    verdict.py). Readers that do not know a field skip it.
    """
    if verdict not in VERDICTS or risk not in RISKS or not _SHA.match(sha):
        raise ValueError("bad verdict marker")
    parts = []
    if repo is not None:
        parts += [f"repo={repo}", f"issue={int(issue)}"]
        # Work with no issue (issue 0) is its subject's (P4b 3c-2); a line about an issue names none.
        if subject:
            if int(issue) or not SUBJECT_RE.fullmatch(subject):
                raise ValueError("a verdict names a subject, plane:<REF>, only for work with no issue")
            parts.append(f"subject={subject}")
    parts += [f"verdict={verdict}", f"risk={risk}", f"sha={sha}"]
    if scope_digest:
        if not re.fullmatch(r"none|[0-9a-f]{64}", scope_digest):
            raise ValueError("bad review scope")
        parts.append(f"scope={scope_digest}")
    if base:
        if not _SHA.match(base):
            raise ValueError("bad base commit")
        parts.append(f"base={base}")
    if error:
        if not re.match(r"^[a-z_]{1,20}$", error):
            raise ValueError("bad error code")
        parts.append(f"error={error}")
    if run:
        parts.append(f"run={int(run)}")
    if round_:
        if not 1 <= int(round_) <= 99:
            raise ValueError("bad round")
        parts.append(f"round={int(round_)}")
    # The model that gave the gate's verdict (a name the gateway knows); left
    # out when it is not one plain word.
    if model and _MODEL.fullmatch(model):
        parts.append(f"model={model}")
    # How a verdict came to be, when not plainly the reviewer's: `round_rule`
    # (agentlib/verdict.py `round_rule`, a request for changes with only
    # minor new points, from fix round 2 on).
    if by:
        if not re.match(r"^[a-z_]{1,20}$", by):
            raise ValueError("bad verdict origin")
        parts.append(f"by={by}")
    # The version of what the reviewer was shown (REVIEW_INPUTS_VERSION), from 2.
    inputs = REVIEW_INPUTS_VERSION if inputs is None else int(inputs)
    if inputs > 1:
        parts.append(f"inputs={inputs}")
    # How many decision records the gate was shown (ticket 716; their ids are on the line's own row).
    if records is not None:
        parts.append(f"records={max(0, int(records))}")
    for key in COVERAGE_FIELDS:
        value = (coverage or {}).get(key)
        if value is None:
            continue
        if key == "complete":
            if value not in ("yes", "no"):
                raise ValueError("bad coverage flag")
            parts.append(f"complete={value}")
        else:
            parts.append(f"{key}={int(value)}")
    # What the gate's answers took: `input`, `output` and
    # `cached` tokens, from the gateway's usage, each only when it gave one.
    # For measuring tokens per review; nothing decides from them.
    for key in REVIEW_TOKEN_FIELDS:
        value = (tokens or {}).get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 10:
            parts.append(f"{key}={value}")
    return "<!-- agent-review " + " ".join(parts) + " -->"


def parse_review_marker(body: str) -> dict | None:
    """The fields of a verdict marker at the very start of a comment, or None."""
    match = _REVIEW.match(body or "")
    if not match:
        return None
    pairs = [pair.split("=", 1) for pair in match.group(1).split()]
    fields = dict(pairs)
    if "scope" in fields and (sum(key == "scope" for key, _ in pairs) != 1
                              or not re.fullmatch(r"none|[0-9a-f]{64}", fields["scope"])):
        return None
    if fields.get("verdict") not in VERDICTS or fields.get("risk") not in RISKS:
        return None
    if not _SHA.match(fields.get("sha", "")):
        return None
    return fields


def ledger_entries(comments: list[dict], author: str) -> list[ReviewEntry]:
    """Every well-formed ledger line written by `author`, oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = comment.get("body") or ""
        fields = parse_review_marker(body)
        if not fields or "repo" not in fields or not fields.get("issue", "").isdigit():
            continue
        if "scope" in fields and comment.get("updated_at") and comment["updated_at"] != comment.get("created_at"):
            continue
        reasons = [line[2:].strip() for line in body.splitlines()[1:] if line.startswith("- ")]
        at = parse_time(comment["created_at"]) if comment.get("created_at") else None
        base = fields.get("base", "") if _SHA.match(fields.get("base", "")) else ""
        run = int(fields["run"]) if fields.get("run", "").isdigit() else 0
        rows = body.splitlines()
        engine = _ENGINE.search(rows[1]) if len(rows) > 1 else None
        round_ = int(fields["round"]) if fields.get("round", "").isdigit() and len(fields["round"]) <= 2 else 0
        model = fields.get("model", "") if _MODEL.fullmatch(fields.get("model", "")) else ""
        by = fields.get("by", "") if re.fullmatch(r"[a-z_]{1,20}", fields.get("by", "")) else ""
        tokens = {k: int(fields[k]) for k in REVIEW_TOKEN_FIELDS if fields.get(k, "").isdigit() and len(fields[k]) <= 10}
        records = int(fields["records"]) if fields.get("records", "").isdigit() and len(fields["records"]) <= 4 else None
        entry = ReviewEntry(fields["repo"], fields["issue"], fields["sha"], fields["verdict"], fields["risk"], fields.get("error", ""), reasons, at, base, run,
                            engine.group(1) if engine else "", round_, model, by, tokens, records)
        # The version of what the reviewer was shown (REVIEW_INPUTS_VERSION); 1 when the line does not say.
        entry.inputs = int(fields["inputs"]) if fields.get("inputs", "").isdigit() and len(fields["inputs"]) <= 4 else 1
        entry.posted = int(fields["posted"]) if fields.get("posted", "").isdigit() and len(fields["posted"]) <= 15 else 0
        entry.scope_digest = fields.get("scope", "")
        entry.alone = controlpaths.gpt_alone_said(body)
        entry.subject = fields["subject"] if fields["issue"] == "0" and SUBJECT_RE.fullmatch(fields.get("subject", "")) else ""
        entry.gate_model = fields.get("gatemodel", "") if _MODEL.fullmatch(fields.get("gatemodel", "")) else ""
        entry.review_context = "fresh" if fields.get("context") == "fresh" else ""
        entry.writer = fields.get("writer", "") if fields.get("writer", "") in FAMILIES else ""
        entry.gate_own = fields.get("gateown") == "yes"
        entry.comment = comment["id"] if isinstance(comment.get("id"), int) and not isinstance(comment.get("id"), bool) else 0
        # Which comment it is, for GitHub's own record of its edits (github.py `edited_comments`; reviewguard).
        entry.node_id = str(comment.get("node_id") or "")
        out.append(entry)
    out.sort(key=lambda e: e.at or datetime.min.replace(tzinfo=timezone.utc))
    return out


# ------------------------------------------------------------------ run ledger
#
# Every start of an agent run is written down in the control repo BEFORE the
# run is dispatched, by the tick. What a run later says about itself cannot
# change the count: after `max_fix_attempts + 1` starts for one issue the
# planner hands it to a person, whatever happened in between.
#
# A work item is (repository, issue, epoch). The epoch is when the start label
# was last applied; re-applying the label starts a new count.

# A value may hold a colon since the lanes (`why=lane:ui`).
_RUN = re.compile(r"\A<!-- agent-run((?: [a-z]+=[A-Za-z0-9._:-]+)+) -->")
_EPOCH = re.compile(r"^(?:0|[0-9]{8}T[0-9]{6}Z)$")
# A start's route (agentlib/labroute.py): `<kind>.<size>`.
_ROUTE_FIELD = re.compile(r"[a-z][a-z0-9_]{0,14}\.[smlu]")
# The routing rules that fired for a start (agentlib/routing.yml; held equal to
# routingrules.LAB_RULES and CHOICE_RULES by tests/test_routing_rules.py): the
# lab route's decision (`rule=`) and the ticket's model and effort (`pick=`).
ROUTE_RULES = ("lab_default", "lab_trial", "lab_unproven", "lab_merges", "lab_shut")
PICK_RULES = ("ticket_model", "ticket_effort", "specialist", "default")
# A shell set's runner label on a start line (business.yml `runners.shells`).
_SHELL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HASH = re.compile(r"^[0-9a-f]{32}$")
# `round`: a work run whose gate asked for changes started the next fix
# round of the same attempt (docs/how-it-works.md, "Fix rounds"). Like a
# hand-over it is not a start: the attempt is counted once, whatever its
# rounds.
# `dispatched`: the work run a start became, by its id, written right after the dispatch (GitHub's
# `return_run_details`); counts nothing, links the run (the hand-off ladder's trail, agentlib/ladder.py).
RUN_KINDS = ("start", "handover", "stale", "cancel", "round", "refund", "merged", "dispatched")
# `refund`: a work run whose reviewer could not answer (the gateway down,
# the second reviewer's job failed) after its commits passed every check.
# That is not the author's doing, so its start does not count, at most this
# many times per count of starts; after that a dead gateway still ends in a
# person, as before.
MAX_REFUNDS = 3
# A start a broker restart voided (a refund line with `restart=`: a job that
# held the run's grants failed while the broker restarted) is taken back on
# its own count, this many times per count of starts, so a few restarts never
# use up the refunds a dead gateway gets, nor stop the ticket. A
# broker that keeps restarting under the same ticket still ends in a person.
MAX_RESTART_REFUNDS = 5
# A start a work run's prepare stopped before any model, to wait (a refund line with `waited=1`: GitHub's
# allowance too low to leave the tick its share, or the store's ledger copies too old; 2026-12-21) is taken
# back on a count of its own, this many times per count of starts: a day of hourly waits. Never one of
# MAX_REFUNDS, which a dead gateway or reviewer needs.
MAX_WAIT_REFUNDS = 24
# How the broker before a restart stopped (its /healthz `previous_stop`; the
# broker's RESTART_CAUSES), on a restart's refund line as `cause=`.
RESTART_CAUSES = ("shutdown", "crash", "first", "unknown")
RUN_MODES = ("", "new", "fix", "restart")
# A Reviews line written for a check before the gate, never a review: the
# checks' refusal, red tests, the stand-in check's findings
# (agentlib/standins.py), private code in a public change
# (agentlib/privatecopy.py), and a public page's statement nothing shows
# (agentlib/pagereview.py: after the gate, and no word on the code). None counts as a review round, a rejection or
# toward the review cap.
PRE_GATE_ERRORS = ("checks", "tests", "standins", "copied", "page")

# How work.py `unchanged_sendback`'s refusal begins: verify refuses a commit an
# earlier run already sent back, quoting who sent it back
# (docs/how-it-works.md, "An unchanged commit is not judged again").
UNCHANGED_SENDBACK = "no change since commit"
_RESTATED_REVIEW = re.compile(re.escape(UNCHANGED_SENDBACK) + r" [0-9a-f]{7,40} was sent back \((gate|second), ")


def restates_review(entry) -> bool:
    """Is this ledger line the checks' refusal of an unchanged commit that a
    reviewer (the gate or the second reviewer, not the tests or the stand-ins)
    sent back in an earlier run? It says that reviewer's word again, so it
    counts as a rejection where the reviewer's own line would."""
    return getattr(entry, "error", "") == "checks" and getattr(entry, "verdict", "") == "request_changes" \
        and any(_RESTATED_REVIEW.search(reason) for reason in (getattr(entry, "reasons", None) or [])[:1])


def epoch_of(when: datetime | None) -> str:
    return when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") if when else "0"


def parse_epoch(value: str) -> datetime | None:
    """The moment an epoch stands for (when the start label went on), or
    None for '0' and anything that is not one."""
    try:
        return datetime.strptime(value or "", "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def task_hash(title: str | None, body: str | None, sources=()) -> str:
    """A fingerprint of an issue's title and body, and of where its opt-in
    lines came from (agentlib/task.py). Taken when the planner decides to
    start work; the run refuses if the task reads differently when it gets
    there."""
    title, body = (title or "").strip(), (body or "").replace("\r\n", "\n").strip()
    text = title + "\x00" + body
    if sources:
        # As a JSON list, which holds no raw NUL: a body can never be made to
        # read as "a body plus sources".
        text = json.dumps([title, body, sorted(sources)], ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def ghost_fields(prefix: str, ghost: dict | None) -> list[str]:
    """`<prefix>=<id> <prefix>by=<how>` for a ghost the planner assigned
    (agentlib/ghosts.py), or nothing. Display data in the ledger, so the
    assignment survives any rebuild of the session store; no decision reads
    it."""
    if not ghost:
        return []
    if not GHOST_ID_RE.fullmatch(str(ghost.get("id") or "")) or ghost.get("assigned_by") not in GHOST_ASSIGNED_BY:
        raise ValueError("bad ghost on a start line")
    # Keys of letters only: a reader from before the field (any key of
    # letters, any value) reads the line as it always did.
    return [f"{prefix}={ghost['id']}", f"{prefix}by={ghost['assigned_by']}"]


def _ghost_of(fields: dict, prefix: str = "ghost") -> dict | None:
    ghost_id, assigned_by = fields.get(prefix, ""), fields.get(f"{prefix}by", "")
    if not GHOST_ID_RE.fullmatch(ghost_id):
        return None
    return {"id": ghost_id, "assigned_by": assigned_by if assigned_by in GHOST_ASSIGNED_BY else "rotation"}


# Why a start's family wrote it (the start line's `why=`, planner
# `writer_for`): a person's `model:` label, lore/canon/art, the second try on
# the other family, the repository's own choice (or the engine's own work, or a
# fix round staying on its attempt's family), the company's shares, the
# other family's plan having no room, or the only family ready.
# `keep`: a fix round or kept work carried on, staying on its attempt's family.
WHY_CODES = ("weights", "label", "lore", "second_try", "plan_room", "project", "only_ready", "keep")
# A lane's code (business.yml `writers.lanes`): `lane:<its name>`.
_LANE_WHY = re.compile(r"lane:[a-z][a-z0-9_]{0,14}")


def why_code(code: str) -> bool:
    """Is this a start line's reason code (WHY_CODES, or a lane's)?"""
    return code in WHY_CODES or bool(_LANE_WHY.fullmatch(code or ""))
_PLAN = re.compile(r"(?:claude-account-[1-9][0-9]?|chatgpt-plan|lab-model)")


def plan_name(family: str, account: int | None) -> str:
    """The plan a start draws on, by name, for the start line's `plan=`:
    `claude-account-<n>`, `chatgpt-plan` (GPT through the gateway) or
    `lab-model`. The store shows it by its display name."""
    if family == "gpt":
        return "chatgpt-plan"
    if family == "lab":
        return "lab-model"
    return f"claude-account-{int(account)}" if account else ""


def run_marker(kind: str, repo: str, issue: int, epoch: str, mode: str = "", account: int = 0, task: str = "", run: int = 0, ghost: dict | None = None,
               round_: int = 0, family: str = "", labelled_by: str = "", label_at: datetime | None = None, trial: bool = False, sandbox: str = "",
               proof: bool = False, gone: int = 0, parked: int = 0, why: str = "", plan: str = "",
               restart: datetime | None = None, model: str = "", work: int = 0, cause: str = "", shell: str = "", infra: str = "",
               tests: str = "", handoff: str = "", tool: str = "", route: str = "", rule: str = "", pick: str = "", subject: str = "",
               reset: datetime | None = None, waited: bool = False) -> str:
    """A run-ledger line. `ghost` (a start or a hand-over): the session's
    ghost, written as `ghost=<id> ghostby=<how>` after the fields the
    planner counts; readers that do not know a field skip it. `round_` (a
    `round` line): which fix round the line starts, as `round=<n>`."""
    if kind not in RUN_KINDS or not _EPOCH.match(epoch) or (task and not _HASH.match(task)) or mode not in RUN_MODES:
        raise ValueError("bad run marker")
    # A round line names the round it starts; a cancel line may name the
    # round it takes back (the dispatch of that round failed).
    if (kind == "round" and not round_) or (round_ and kind not in ("round", "cancel")) or not 0 <= int(round_) <= 99:
        raise ValueError("a round line names its round, and only a round or cancel line may")
    parts = [f"kind={kind}", f"repo={repo}", f"issue={int(issue)}", f"epoch={epoch}"]
    if mode:
        parts.append(f"mode={mode}")
    if account:
        parts.append(f"account={int(account)}")
    if task:
        parts.append(f"task={task}")
    if run:
        parts.append(f"run={int(run)}")
    if round_:
        parts.append(f"round={int(round_)}")
    if family in OTHER_WRITERS:
        # The run is written by GPT (docs/how-it-works.md, "Which model
        # writes"): its review is by another family. Claude is the default.
        parts.append(f"family={family}")
    elif family not in ("", "claude"):
        raise ValueError("bad family")
    parts += ghost_fields("ghost", ghost)
    # A start: who put the start label on and when, for the
    # time from a person's word to a merged change.
    # Keys are letters only: every reader of this line (`_RUN`) takes no
    # other key, and a line it cannot read is a start it does not count.
    if labelled_by and _LOGIN.fullmatch(labelled_by):
        parts.append(f"labeller={labelled_by}")
    if label_at is not None:
        parts.append(f"labelled={epoch_of(label_at)}")
    # A start: why its family wrote it and the plan it draws on.
    if why or plan:
        if kind != "start" or (why and not why_code(why)) or (plan and not _PLAN.fullmatch(plan)):
            raise ValueError("only a start line says why and on which plan, in its codes")
        parts += ([f"why={why}"] if why else []) + ([f"plan={plan}"] if plan else [])
    # A start: the writer's model, by the name business.yml gives it (the ladder's trail).
    if model:
        if kind != "start" or not _MODEL.fullmatch(model):
            raise ValueError("only a start line names its writer's model, one plain name")
        parts.append(f"model={model}")
    # A start: the shell set its model job asks for, by its own label, when
    # the planner picked one by free room (lanes.pick_shell). The planner
    # counts each set's work in flight from these.
    if shell:
        if kind != "start" or not _SHELL.fullmatch(shell):
            raise ValueError("only a start line names its shell set, one runner label")
        parts.append(f"shell={shell}")
    # A start for red checks: the signature of the failures it was started
    # for (agentlib/nextstep.py), so a later round sees the same one again.
    if tests:
        if kind != "start" or not re.fullmatch(r"[0-9a-f]{12}", tests):
            raise ValueError("only a start line names its failures' signature, twelve hex characters")
        parts.append(f"tests={tests}")
    # A start that took over from a lab attempt on a quick ticket: why it handed off (agentlib/quicktrial.py).
    if handoff:
        if kind != "start" or not re.fullmatch(r"[a-z_]{1,12}", handoff):
            raise ValueError("only a start line names a hand-off reason, one code")
        parts.append(f"handoff={handoff}")
    # A start: the ticket's route, its kind and size (agentlib/labroute.py),
    # from which the tick learns where the lab's model may write.
    if route:
        if kind != "start" or not _ROUTE_FIELD.fullmatch(route):
            raise ValueError("only a start line names its route, <kind>.<size>")
        parts.append(f"route={route}")
    # A start: the routing rules that fired (routing.yml), so the shift doctor
    # can count what each rule sent where: the lab route's (when one was asked)
    # and the ticket's model and effort.
    if rule or pick:
        if kind != "start" or (rule and rule not in ROUTE_RULES) or (pick and pick not in PICK_RULES):
            raise ValueError("only a start line names the routing rules that fired, by their ids")
        parts += ([f"rule={rule}"] if rule else []) + ([f"pick={pick}"] if pick else [])
    # A `dispatched` line: the work run's id (`run` stays the tick's). A cancel line: the run its start check
    # stopped, whose start it takes back (planner `refused_start`).
    if work:
        if kind not in ("dispatched", "cancel") or round_:
            raise ValueError("only a dispatched line, or a start's cancel line, names the work run")
        parts.append(f"work={int(work)}")
    if trial:
        # A trial repository's run (business.yml `scope.trial_repos`): a
        # measurement of the business leaves it out.
        parts.append("trial=1")
    # A proof run (a person's `proof:any` label): its model job went to the
    # wide label though the repository is amd64. The record of it; nothing
    # marks the repository from it.
    if proof:
        if kind != "start":
            raise ValueError("only a start line says it was a proof")
        parts.append("proof=any")
    # A refund for a memory kill: the sandbox size the next start runs on.
    if sandbox:
        if kind != "refund" or sandbox not in ("small", "standard", "large"):
            raise ValueError("only a refund line names a sandbox size")
        parts.append(f"sandbox={sandbox}")
    # A refund because the earlier work a run was to carry on was gone: the
    # run whose archive it was, so that work is not handed out again.
    if gone:
        if kind != "refund" or not 0 < int(gone) < 10 ** 15:
            raise ValueError("only a refund line names a run whose archive is gone")
        parts.append(f"gone={int(gone)}")
    # The tick's refund of a parked attempt (docs/how-it-works.md, "A parked
    # run"): the work run whose parked line it is. The planner counts it only
    # with that line, checked like a start.
    if parked:
        if kind != "refund" or not 0 < int(parked) < 10 ** 15:
            raise ValueError("only a refund line names a parked run")
        parts.append(f"parked={int(parked)}")
    # A refund because the account broker restarted while a job of the run
    # that held its grants failed (scripts/work.py `broker_restart_during`):
    # when that broker started. The starts voided per restart are these
    # lines counted by it (`restart_refunds`).
    if restart is not None:
        if kind != "refund":
            raise ValueError("only a refund line names a broker restart")
        parts.append(f"restart={epoch_of(restart)}")
        # How the broker before it stopped (RESTART_CAUSES), when known.
        if cause:
            if cause not in RESTART_CAUSES:
                raise ValueError("a restart's cause is one of RESTART_CAUSES")
            parts.append(f"cause={cause}")
    elif cause:
        raise ValueError("only a restart's refund line names a cause")
    # A refund because the run failed on infrastructure (agentlib/failcause.py,
    # ticket 1543): which, so the doctor and the planner can count them.
    if infra:
        if kind != "refund" or infra not in failcause.CAUSES:
            raise ValueError("only a refund line names an infrastructure cause, one of failcause.CAUSES")
        parts.append(f"infra={infra}")
    # The program the runner lacked (`infra=tool_missing`): the doctor names it.
    if tool:
        if infra != "tool_missing" or not _TOOL.fullmatch(tool):
            raise ValueError("only a tool_missing refund names its tool, a bare program name")
        parts.append(f"tool={tool}")
    # When GitHub said its allowance comes back (`infra=github_allowance`): the
    # planner's hold on every start lifts then (agentlib/infrahold.py), no later.
    if reset is not None:
        if infra != "github_allowance":
            raise ValueError("only a github_allowance refund names the allowance's reset")
        parts.append(f"reset={epoch_of(reset)}")
    # A start stopped before any model to wait (MAX_WAIT_REFUNDS).
    if waited:
        if kind != "refund":
            raise ValueError("only a refund line says it waited")
        parts.append("waited=1")
    # The work's subject (`plane:<REF>`), last:
    # a line keyed by the Plane item as well as, or instead of (issue 0), the issue.
    if subject:
        if not SUBJECT_RE.fullmatch(subject):
            raise ValueError("a run line's subject is plane:<REF>")
        parts.append(f"subject={subject}")
    return "<!-- agent-run " + " ".join(parts) + " -->"


_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{0,40}")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")


def merged_marker(repo: str, issue: int, pr: int, sha: str, run: int, by: str, work_run: int = 0, trial: bool = False, subject: str = "") -> str:
    """`kind=merged`: a change of the agents' merged. `run` is
    the run that writes the line (the tick that merged it), `by` who merged
    it (`tick`, or a person's login), `work` the work run whose commits the
    approval that merged it was for (0 when not known). `subject`: a Plane
    item's work with no issue (issue 0; P4b 3c-5), last on the line."""
    if not re.fullmatch(_NAME, repo) or not _SHA.match(sha) or not (by in ("tick", "person") or _LOGIN.fullmatch(by)):
        raise ValueError("bad merged line")
    return (f"<!-- agent-run kind=merged repo={repo} issue={int(issue)} epoch=0 pr={int(pr)} sha={sha} run={int(run)} by={by}"
            + (f" work={int(work_run)}" if work_run else "") + (" trial=1" if trial else "") + _subject_part(issue, subject) + " -->")


_SANDBOX_LINE = re.compile(r"\A<!-- agent-sandbox repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) size=(small|standard|large) "
                           r"peak=([0-9]{1,7}) total=([0-9]{1,7}) killed=(yes|no)(?: children=([0-9]{1,4}))? -->")


def sandbox_line(repo: str, issue: int, run: int, size: str, memory: dict | None, killed: bool) -> str:
    """`<!-- agent-sandbox repo= issue= run= size= peak=<MiB> total=<MiB>
    killed=yes|no [children=<n>] -->` on the Runs ledger: a run killed for
    memory, or one that used 80% or more of its sandbox (ticket 432/433), for
    the shift doctor's one finding per repository per week. 0 for a number not
    known. `children`: processes the kernel ended for memory while the run
    itself went on (the memory sampler's `oom_kills`); left out when none."""
    peak = int(((memory or {}).get("peak") or {}).get("used") or 0)
    total = int((memory or {}).get("total") or 0)
    line = f"<!-- agent-sandbox repo={repo} issue={int(issue)} run={int(run)} size={size} peak={peak} total={total} killed={'yes' if killed else 'no'}"
    children = 0 if killed else min(9999, int((memory or {}).get("oom_kills") or 0))
    line += (f" children={children}" if children else "") + " -->"
    if not _SANDBOX_LINE.match(line):
        raise ValueError("bad sandbox line")
    return line + f"\n{repo}#{int(issue)}: " + ("killed for memory" if killed else
                                                   f"{children} process(es) the run started were killed for memory, and the run went on" if children else
                                                   "used 80% or more of its sandbox") + f" (`{size}`)"


# The writer's session in a fix round (docs/how-it-works.md, "The writer's
# session"): which arm of the trial the ticket is in (`arm`, by its number),
# what the run did (`state`) and why it went cold (`why`), whether it kept
# its own session for the next round (`saved`), and how many test files the
# round's own commits changed (`testedits`, -1 when not known).
WRITER_ARMS = ("resumed", "cold")
WRITER_WHY = ("ok", "coin", "family", "none", "hash", "ticket", "cwd", "refused", "error", "gone")
WRITER_SAVED = ("yes", "no", "scrubbed", "large")
_WRITER_LINE = re.compile(r"\A<!-- agent-writer repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) round=([0-9]{1,2}) "
                          r"arm=(resumed|cold) state=(resumed|cold) why=([a-z]{1,10}) saved=(yes|no|scrubbed|large) testedits=(-1|[0-9]{1,5}) -->")


def writer_line(repo: str, issue: int, run: int, round_: int, arm: str, state: str, why: str, saved: str, testedits: int) -> str:
    """`<!-- agent-writer repo= issue= run= round= arm= state= why= saved=
    testedits= -->` on the Runs ledger, one per fix round's run."""
    if arm not in WRITER_ARMS or state not in WRITER_ARMS or why not in WRITER_WHY or saved not in WRITER_SAVED:
        raise ValueError("bad writer line")
    line = (f"<!-- agent-writer repo={repo} issue={int(issue)} run={int(run)} round={int(round_)} arm={arm} state={state} why={why} "
            f"saved={saved} testedits={max(-1, int(testedits))} -->")
    if not _WRITER_LINE.match(line):
        raise ValueError("bad writer line")
    said = {"ok": "resumed its own session", "coin": "started cold (this ticket is in the cold arm)", "family": "started cold (only Claude resumes yet)",
            "none": "started cold (no session was kept)", "hash": "started cold (the kept session did not match its hash)",
            "ticket": "started cold (the kept session was not this ticket's)", "cwd": "started cold (another working directory)",
            "refused": "started cold (the CLI could not resume it)", "error": "started cold (the session could not be restored)",
            "gone": "started cold (the kept session could not be fetched)"}[why]
    return line + f"\n{repo}#{int(issue)}: fix round {int(round_)} {said}"


def writer_entries(comments: list[dict], author: str) -> list[dict]:
    """Every writer line by `author`: {repo, issue, run, round, arm, state, why, saved, testedits, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _WRITER_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, issue, run, round_, arm, state, why, saved, edits = found.groups()
            out.append({"repo": repo, "issue": int(issue), "run": int(run), "round": int(round_), "arm": arm, "state": state, "why": why, "saved": saved,
                        "testedits": int(edits), "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# The skill and knowledge files a writer read (agentlib/skilluse.py), one per line after the marker.
_SKILLS_LINE = re.compile(r"\A<!-- agent-skills repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) read=([0-9]{1,2}) -->")
_SKILL_PATH = re.compile(r"[A-Za-z0-9._/+-]{1,255}")


def skills_line(repo: str, issue: int, run: int, paths: list[str]) -> str:
    """`<!-- agent-skills repo= issue= run= read=<n> -->` on the Runs ledger,
    then the files, one per line as `- <path>`: what the run's writer read,
    for the shift doctor's `skill_use` check."""
    paths = [p for p in paths if _SKILL_PATH.fullmatch(p) and ".." not in p.split("/")][:20]
    line = f"<!-- agent-skills repo={repo} issue={int(issue)} run={int(run)} read={len(paths)} -->"
    if not paths or not _SKILLS_LINE.match(line):
        raise ValueError("bad skills line")
    return line + f"\n{repo}#{int(issue)}: the writer read {len(paths)} skill or knowledge file(s)\n" + "\n".join(f"- {p}" for p in paths)


def skills_entries(comments: list[dict], author: str) -> list[dict]:
    """Every skills line by `author`: {repo, issue, run, paths, at}; only as
    many paths as the marker says."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = str(comment.get("body") or "")
        found = _SKILLS_LINE.match(body)
        if not found:
            continue
        listed = [line[2:] for line in body.splitlines()[2:] if line.startswith("- ") and _SKILL_PATH.fullmatch(line[2:])][:int(found.group(4))]
        out.append({"repo": found.group(1), "issue": int(found.group(2)), "run": int(found.group(3)), "paths": listed,
                    "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# A run that should have had the ghosts tool and went on without it (work.py
# GHOSTS_TOOL; agentlib/mcpkit.WHY_CODES), for the shift doctor's `ghosts_tool` check.
_MCP_LINE = re.compile(r"\A<!-- agent-mcp repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) why=(no_script|timeout|install) -->")
MCP_WHY_WORDS = {"no_script": "the engine had no scripts/ensure-mcp.sh", "timeout": "installing the MCP SDK timed out",
                 "install": "the MCP SDK could not be installed"}


def mcp_line(repo: str, issue: int, run: int, why: str) -> str:
    """`<!-- agent-mcp repo= issue= run= why=no_script|timeout|install -->`
    on the Runs ledger, then a line in words."""
    line = f"<!-- agent-mcp repo={repo} issue={int(issue)} run={int(run)} why={why} -->"
    if why not in MCP_WHY_WORDS or not _MCP_LINE.match(line):
        raise ValueError("bad mcp line")
    return line + f"\n{repo}#{int(issue)}: the run went on without the ghosts tool ({MCP_WHY_WORDS[why]})"


def mcp_entries(comments: list[dict], author: str) -> list[dict]:
    """Every mcp line by `author`: {repo, issue, run, why, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _MCP_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, issue, run, why = found.groups()
            out.append({"repo": repo, "issue": int(issue), "run": int(run), "why": why,
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


def sandbox_entries(comments: list[dict], author: str) -> list[dict]:
    """Every sandbox line by `author`: {repo, issue, run, size, peak, total, killed, children, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _SANDBOX_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, issue, run, size, peak, total, killed, children = found.groups()
            out.append({"repo": repo, "issue": int(issue), "run": int(run), "size": size, "peak": int(peak), "total": int(total), "killed": killed == "yes",
                        "children": int(children or 0), "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# A ghost's run that installed its MCP SDK from PyPI although its trusted
# jobs announced the kit in the sandbox cache, because the cache let it down
# (agentlib/mcpkit.CACHE_MISS_CODES), for the shift doctor's
# `mcp_cache` check.
_MCP_CACHE_LINE = re.compile(r"\A<!-- agent-mcp-cache repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) why=(refused|unreachable|hash|unpack) -->")
MCP_CACHE_WORDS = {"refused": "the cache front refused the archive", "unreachable": "the cache front did not answer",
                   "hash": "the cache front served another archive", "unpack": "the archive did not unpack"}


def mcp_cache_line(repo: str, issue: int, run: int, why: str) -> str:
    """`<!-- agent-mcp-cache repo= issue= run= why=refused|unreachable|hash|unpack -->`
    on the Runs ledger, then a line in words."""
    line = f"<!-- agent-mcp-cache repo={repo} issue={int(issue)} run={int(run)} why={why} -->"
    if why not in MCP_CACHE_WORDS or not _MCP_CACHE_LINE.match(line):
        raise ValueError("bad mcp cache line")
    return line + f"\n{repo}#{int(issue)}: the MCP SDK came from PyPI, not the sandbox cache ({MCP_CACHE_WORDS[why]})"


def mcp_cache_entries(comments: list[dict], author: str) -> list[dict]:
    """Every mcp cache line by `author`: {repo, issue, run, why, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _MCP_CACHE_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, issue, run, why = found.groups()
            out.append({"repo": repo, "issue": int(issue), "run": int(run), "why": why,
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# A ghost's run that downloaded its repository's dependencies although the
# cachelookup job announced its prepared caches for the run's machine,
# because the sandbox cache let it down (agentlib/repocache.MISS_CODES;
# ticket 613), for the shift doctor's `repo_cache` check.
_REPO_CACHE_LINE = re.compile(r"\A<!-- agent-repo-cache repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) run=([0-9]{1,15}) why=(refused|unreachable|hash|unpack) -->")
REPO_CACHE_WORDS = MCP_CACHE_WORDS


def repo_cache_line(repo: str, issue: int, run: int, why: str) -> str:
    """`<!-- agent-repo-cache repo= issue= run= why=refused|unreachable|hash|unpack -->`
    on the Runs ledger, then a line in words."""
    line = f"<!-- agent-repo-cache repo={repo} issue={int(issue)} run={int(run)} why={why} -->"
    if why not in REPO_CACHE_WORDS or not _REPO_CACHE_LINE.match(line):
        raise ValueError("bad repo cache line")
    return line + f"\n{repo}#{int(issue)}: the dependencies were downloaded, not taken from the prepared sandbox cache ({REPO_CACHE_WORDS[why]})"


def repo_cache_entries(comments: list[dict], author: str) -> list[dict]:
    """Every repo cache line by `author`: {repo, issue, run, why, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _REPO_CACHE_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, issue, run, why = found.groups()
            out.append({"repo": repo, "issue": int(issue), "run": int(run), "why": why,
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# A plan action Act has no handler for (scripts/act.py `Actor.run`): the
# tick skips it and goes on, and writes one line a tick per action type for
# the shift doctor's `act_unknown` check. 2026-12-12: the planner's
# `lapse_block` had no handler, and Act's exit code 1 failed the whole tick.
_ACT_UNKNOWN_LINE = re.compile(r"\A<!-- agent-act-unknown type=([a-z0-9_]{1,60}) count=([0-9]{1,6}) run=([0-9]{1,15}) -->")


def act_unknown_type(value) -> str:
    """A plan action's type as the line may carry it: lower-case letters,
    digits and `_`, at most 60; anything else is `invalid`."""
    text = value if isinstance(value, str) else ""
    return text if re.fullmatch(r"[a-z0-9_]{1,60}", text) else "invalid"


def act_unknown_line(kind: str, count: int, run: int, where: list) -> str:
    """`<!-- agent-act-unknown type= count= run= -->` on the Runs ledger, then
    a line in words naming up to five of the tickets it was planned for."""
    line = f"<!-- agent-act-unknown type={kind} count={int(count)} run={int(run)} -->"
    if not _ACT_UNKNOWN_LINE.match(line):
        raise ValueError("bad act unknown line")
    named = ", ".join(str(w)[:120] for w in where[:5]) + (" and more" if len(where) > 5 else "")
    return line + f"\nAct has no handler for the planned action `{kind}`; it skipped it {int(count)} time(s) this tick" + (f" ({named})" if named else "")


def act_unknown_entries(comments: list[dict], author: str) -> list[dict]:
    """Every act unknown line by `author`: {type, count, run, words, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = str(comment.get("body") or "")
        found = _ACT_UNKNOWN_LINE.match(body)
        if found:
            kind, count, run = found.groups()
            words = body.split("\n", 1)[1][:600] if "\n" in body else ""
            out.append({"type": kind, "count": int(count), "run": int(run), "words": words,
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# A repository's cache that cache.yml was started for by a work run's finish
# job, because the run's lock files gave a key the broker does not keep
# (ticket 613, part 3): once per key a day (scripts/repo_cache_rebuild.py).
_CACHE_BUILD_LINE = re.compile(r"\A<!-- agent-cache-build repo=([A-Za-z0-9._-]{1,100}) ecosystem=(go|pnpm|sandbox) "
                               r"dir=(\.|[A-Za-z0-9_][A-Za-z0-9._/-]{0,200}) arch=(amd64|arm64) key=([0-9a-f]{64}) run=([0-9]{1,15}) -->")


def cache_build_line(repo: str, ecosystem: str, folder: str, arch: str, key: str, run: int) -> str:
    """`<!-- agent-cache-build repo= ecosystem= dir= arch= key= run= -->` on the
    Runs ledger, then a line in words."""
    line = f"<!-- agent-cache-build repo={repo} ecosystem={ecosystem} dir={folder} arch={arch} key={key} run={int(run)} -->"
    if not _CACHE_BUILD_LINE.match(line) or ".." in folder.split("/"):
        raise ValueError("bad cache build line")
    if ecosystem == "sandbox":
        return line + f"\n{repo}: the company's sandbox snapshot for {arch} is being built (its description changed, or a new week began)"
    return line + f"\n{repo}: its {ecosystem} cache in {folder} for {arch} is being rebuilt (the lock files changed since it was built)"


def cache_build_entries(comments: list[dict], author: str) -> list[dict]:
    """Every cache build line by `author`: {repo, ecosystem, dir, arch, key, run, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _CACHE_BUILD_LINE.match(str(comment.get("body") or ""))
        if found:
            repo, ecosystem, folder, arch, key, run = found.groups()
            out.append({"repo": repo, "ecosystem": ecosystem, "dir": folder, "arch": arch, "key": key, "run": int(run),
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


# Where VECTOR's seat stood when a desk run ended (docs/desk.md, "Signing the
# seat in"): `signed_in` (a sign-in desk saw it signed in, or it got past
# Meet's green room), `signed_out` (Meet asked it to sign in), or
# `not_signed_in` (a sign-in desk closed before it was). For the shift
# doctor's `desk_seat` check.
_DESK_SEAT_LINE = re.compile(r"\A<!-- agent-desk-seat state=(signed_in|signed_out|not_signed_in) mode=(call|sign_in) run=([0-9]{1,15}) -->")
DESK_SEAT_WORDS = {"signed_in": "VECTOR's seat is signed in", "signed_out": "Meet asked VECTOR's seat to sign in: it is signed out",
                   "not_signed_in": "a sign-in desk closed before VECTOR's seat was signed in"}


def desk_seat_line(state: str, mode: str, run: int) -> str:
    """`<!-- agent-desk-seat state= mode= run= -->` on the Runs ledger, then a line in words."""
    line = f"<!-- agent-desk-seat state={state} mode={mode} run={int(run)} -->"
    if state not in DESK_SEAT_WORDS or not _DESK_SEAT_LINE.match(line):
        raise ValueError("bad desk seat line")
    return line + f"\nVECTOR's desk ({'sign-in' if mode == 'sign_in' else 'call'}, run {int(run)}): {DESK_SEAT_WORDS[state]}"


def desk_seat_entries(comments: list[dict], author: str) -> list[dict]:
    """Every desk seat line by `author`: {state, mode, run, at}, as written."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _DESK_SEAT_LINE.match(str(comment.get("body") or ""))
        if found:
            state, mode, run = found.groups()
            out.append({"state": state, "mode": mode, "run": int(run), "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


WAITS_TITLE = "Waits"
WAITS_BODY = ("What waited at each tick, one comment per tick, written by the tick: every issue or pull request the plan "
              "left waiting, with the kind of wait. For the time a change spends waiting, and on what.")
MAX_WAITS_CHARS = 60_000         # of one line; a comment of GitHub's, and a line of the store, hold 65,536
_WAIT_KIND = re.compile(r"[a-z_-]{1,30}")


# Who moved a waiting item to another kind, or out of the waits:
# the tick's own plan (it started, merged, reviewed or labelled it), the lead
# (VECTOR's moves on stopped work), a ghost (its run answered or ended its
# parked question), or a person (a label or an answer by hand).
MOVERS = ("tick", "lead", "ghost", "person")
_RULE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def _within(rows: list, chars: int) -> int:
    """How many of `rows`, a line each, fit in `chars`."""
    for n, row in enumerate(rows):
        chars -= len(row) + 1
        if chars < 0:
            return n
    return len(rows)


def waits_comment(run: int, at: datetime, waiting: list[dict], moved: list[dict] | None = None) -> str:
    """`<!-- agent-waits run=<tick> at=<time> count=<n> -->` and one row per
    wait, `repo#number kind [rule=<the planner's rule>]` (`repo#-` for a
    wait about a whole repository): the kind and the rule only, never the
    words of why. Then one row per item that moved since the tick before
    (`waits_moves`): `repo#number moved by=<who> from=<its kind then>`.
    `count` is how many wait, also when a comment cannot hold them all: then
    the last waits are left out, and act.py says so (300 rows and a count of
    300 until 2026-12-24, however many waited)."""
    rows, moves = [], []
    for wait in waiting:
        repo, number, kind = str(wait.get("repo") or ""), wait.get("number"), str(wait.get("kind") or "")
        if not re.fullmatch(_NAME, repo) or not _WAIT_KIND.fullmatch(kind) or kind == "moved":
            continue
        rule = str(wait.get("rule") or "")
        rows.append(f"{repo}#{int(number) if isinstance(number, int) and not isinstance(number, bool) else '-'} {kind}"
                    + (f" rule={rule}" if _RULE.fullmatch(rule) else ""))
    count = len(rows)
    for move in moved or []:
        repo, number, by, was = str(move.get("repo") or ""), move.get("number"), move.get("by"), str(move.get("from") or "")
        if not re.fullmatch(_NAME, repo) or by not in MOVERS or not _WAIT_KIND.fullmatch(was):
            continue
        moves.append(f"{repo}#{int(number) if isinstance(number, int) and not isinstance(number, bool) else '-'} moved by={by} from={was}")
    moves = moves[:_within(moves, MAX_WAITS_CHARS // 2)]
    rows = rows[:_within(rows, MAX_WAITS_CHARS - sum(len(m) + 1 for m in moves))] + moves
    return f"<!-- agent-waits run={int(run)} at={epoch_of(at)} count={count} -->" + "".join(f"\n{row}" for row in rows)


_WAITS_HEAD = re.compile(r"\A<!-- agent-waits run=([0-9]{1,15}) at=([0-9]{8}T[0-9]{6}Z) count=([0-9]{1,7}) -->")
_WAITS_ROW = re.compile(rf"^({_NAME})#([0-9]{{1,9}}|-) ([a-z_-]{{1,30}})(?: rule=([a-z][a-z0-9_]{{0,39}}))?$")
_MOVED_ROW = re.compile(rf"^({_NAME})#([0-9]{{1,9}}|-) moved by=({'|'.join(MOVERS)}) from=([a-z_-]{{1,30}})$")


def waits_size(text: str) -> tuple[int, int]:
    """(the rows a Waits line holds, the waits it counts)."""
    return text.count("\n"), int(_WAITS_HEAD.match(text).group(3))


def waits_entries(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed Waits line written by `author`: {run, at, kinds:
    {kind: how many rows}, rows: [{item, kind, rule}], moves: [{item, by,
    from}]}, oldest first (`waits_comment`'s shape; a line before the rule
    and the moves has neither)."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        lines = str(comment.get("body") or "").split("\n")
        head = _WAITS_HEAD.match(lines[0]) if lines else None
        if not head:
            continue
        kinds: dict = {}
        rows, moves = [], []
        for row in lines[1:]:
            moved = _MOVED_ROW.match(row.strip())
            if moved:
                moves.append({"item": f"{moved.group(1)}#{moved.group(2)}", "by": moved.group(3), "from": moved.group(4)})
                continue
            found = _WAITS_ROW.match(row.strip())
            if found and found.group(3) != "moved":
                kinds[found.group(3)] = kinds.get(found.group(3), 0) + 1
                rows.append({"item": f"{found.group(1)}#{found.group(2)}", "kind": found.group(3), "rule": found.group(4) or ""})
        out.append({"run": int(head.group(1)), "at": parse_epoch(head.group(2)), "kinds": kinds, "rows": rows, "moves": moves})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# The action types of a tick's plan, by who they move a waiting item for.
_MOVED_BY_ACTION = {"unstick": "lead", "for_builder": "lead", "unpark": "ghost", "parked_ended": "ghost"}


def waits_moves(previous: dict | None, waiting: list[dict], actions: list[dict]) -> list[dict]:
    """What moved since the tick before: each item of the last
    Waits line (`previous`, a `waits_entries` entry) that is now waiting
    under another kind, or no longer waiting, with who moved it: the lead
    or a ghost when this tick's plan carries their move for it
    (`_MOVED_BY_ACTION`), the tick when its plan acted on it otherwise, and
    a person when nothing in the plan did (a label or an answer by hand).
    A wait about a whole repository (`repo#-`) is never a move."""
    if not previous:
        return []
    now = {}
    for wait in waiting:
        if isinstance(wait, dict) and isinstance(wait.get("number"), int) and not isinstance(wait.get("number"), bool):
            now[f"{wait.get('repo')}#{wait['number']}"] = str(wait.get("kind") or "")
    acted: dict = {}
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        number = next((action.get(k) for k in ("issue", "number", "pr", "label_number") if isinstance(action.get(k), int)
                       and not isinstance(action.get(k), bool)), None)
        if number is None or not action.get("repo"):
            continue
        who = _MOVED_BY_ACTION.get(str(action.get("type")), "tick")
        key = f"{action['repo']}#{number}"
        if acted.get(key) not in ("lead", "ghost"):
            acted[key] = who
    out = []
    for row in previous.get("rows") or []:
        item, was = row["item"], row["kind"]
        if item.endswith("#-") or now.get(item) == was:
            continue
        repo, number = item.rsplit("#", 1)
        out.append({"repo": repo, "number": int(number), "from": was, "by": acted.get(item, "person")})
    return out


def hand_moves(entries: list[dict]) -> dict:
    """The moves of `waits_entries` by day (UTC): {day: {"moved": n, "by_hand": n,
    "by": {who: n}}}, for the retro's "moved by hand: N of M"."""
    days: dict = {}
    for entry in entries:
        if not entry.get("at") or not entry.get("moves"):
            continue
        day = days.setdefault(entry["at"].strftime("%Y-%m-%d"), {"moved": 0, "by_hand": 0, "by": {}})
        for move in entry["moves"]:
            day["moved"] += 1
            day["by"][move["by"]] = day["by"].get(move["by"], 0) + 1
            if move["by"] == "person":
                day["by_hand"] += 1
    return days


def merged_entries(comments: list[dict], author: str) -> list[dict]:
    """Every merged line by `author`: {repo, issue, pr, sha, run, by, work, trial, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        match = _RUN.match(comment.get("body") or "")
        if not match:
            continue
        fields = dict(pair.split("=", 1) for pair in match.group(1).split())
        if fields.get("kind") != "merged" or not fields.get("issue", "").isdigit() or not fields.get("pr", "").isdigit() or not _SHA.match(fields.get("sha", "")):
            continue
        out.append({"repo": fields.get("repo", ""), "issue": int(fields["issue"]), "pr": int(fields["pr"]), "sha": fields["sha"],
                    "run": int(fields["run"]) if fields.get("run", "").isdigit() else 0, "by": fields.get("by", ""),
                    "work": int(fields["work"]) if fields.get("work", "").isdigit() else 0, "trial": fields.get("trial") == "1",
                    # A Plane item's work with no issue (issue 0): its subject (P4b 3c-5); '' otherwise.
                    "subject": fields["subject"] if fields["issue"] == "0" and SUBJECT_RE.fullmatch(fields.get("subject", "")) else "",
                    "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    return out


def newest_edited(comments: list[dict], author: str) -> str:
    """When the newest line of `author`'s that was edited since was written, or '' for none (planner `writers`)."""
    return max((str(c.get("created_at") or "") for c in comments if (c.get("user") or {}).get("login") == author
                and c.get("updated_at") and c["updated_at"] != c.get("created_at")), default="")


def run_fields(body: str) -> dict:
    """What a run-ledger line says, as it says it, or {}: it is none. For a reader that only asks what it was about."""
    match = _RUN.match(body or "")
    return dict(pair.split("=", 1) for pair in match.group(1).split()) if match else {}


def run_entries(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed run-ledger line written by `author`, oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        match = _RUN.match(comment.get("body") or "")
        if not match:
            continue
        fields = dict(pair.split("=", 1) for pair in match.group(1).split())
        if fields.get("kind") not in RUN_KINDS or not fields.get("issue", "").isdigit() or not _EPOCH.match(fields.get("epoch", "")):
            continue
        out.append({
            "kind": fields["kind"], "repo": fields.get("repo", ""), "issue": int(fields["issue"]), "epoch": fields["epoch"],
            "mode": fields.get("mode", ""), "account": int(fields["account"]) if fields.get("account", "").isdigit() else 0,
            "task": fields.get("task", "") if _HASH.match(fields.get("task", "")) else "",
            "run": int(fields["run"]) if fields.get("run", "").isdigit() else 0,
            "round": int(fields["round"]) if fields.get("round", "").isdigit() and len(fields["round"]) <= 2 else 0,
            "family": fields.get("family") if fields.get("family") in OTHER_WRITERS else "claude",
            "at": parse_time(comment["created_at"]) if comment.get("created_at") else None,
            "ghost": _ghost_of(fields),
            "trial": fields.get("trial") == "1",
            "sandbox": fields.get("sandbox") if fields.get("sandbox") in ("small", "standard", "large") else "",
            "gone": int(fields["gone"]) if fields.get("gone", "").isdigit() and len(fields["gone"]) <= 15 else 0,
            "parked": int(fields["parked"]) if fields.get("parked", "").isdigit() and len(fields["parked"]) <= 15 else 0,
            "restart": fields["restart"] if fields.get("kind") == "refund" and parse_epoch(fields.get("restart", "")) else "",
            "cause": fields["cause"] if fields.get("kind") == "refund" and fields.get("cause") in RESTART_CAUSES else "",
            "infra": fields["infra"] if fields.get("kind") == "refund" and fields.get("infra") in failcause.CAUSES else "",
            "tool": fields["tool"] if fields.get("infra") == "tool_missing" and _TOOL.fullmatch(fields.get("tool", "")) else "",
            # When the allowance comes back, for an `infra=github_allowance` refund (infrahold), or None.
            "reset": parse_epoch(fields.get("reset", "")) if fields.get("infra") == "github_allowance" else None,
            # A start stopped before any model to wait (MAX_WAIT_REFUNDS).
            "waited": fields.get("kind") == "refund" and fields.get("waited") == "1",
            # Why that family wrote it and the plan it drew on (planner `writer_for`), for the store's cards.
            "why": fields.get("why") if why_code(fields.get("why", "")) else "",
            "plan": fields.get("plan") if _PLAN.fullmatch(fields.get("plan", "")) else "",
            # The writer's model (a start) and the work run a start became (a `dispatched` line).
            "model": fields.get("model") if _MODEL.fullmatch(fields.get("model", "")) else "",
            "work": int(fields["work"]) if fields.get("work", "").isdigit() and len(fields["work"]) <= 15 else 0,
            # The shell set a start's model job asks for (planner `shell_busy`), or ''.
            "shell": fields["shell"] if fields.get("kind") == "start" and _SHELL.fullmatch(fields.get("shell", "")) else "",
            # The signature of the failing checks a start was for (agentlib/nextstep.py), or ''.
            "tests": fields["tests"] if fields.get("kind") == "start" and re.fullmatch(r"[0-9a-f]{12}", fields.get("tests", "")) else "",
            # A quick ticket's hand-off from the lab (agentlib/quicktrial.py REASONS), or ''.
            "handoff": fields["handoff"] if fields.get("kind") == "start" and re.fullmatch(r"[a-z_]{1,12}", fields.get("handoff", "")) else "",
            # The ticket's kind and size (agentlib/labroute.py), or ''.
            "route": fields["route"] if fields.get("kind") == "start" and _ROUTE_FIELD.fullmatch(fields.get("route", "")) else "",
            # The routing rules that fired (routing.yml), or ''.
            "rule": fields["rule"] if fields.get("kind") == "start" and fields.get("rule") in ROUTE_RULES else "",
            "pick": fields["pick"] if fields.get("kind") == "start" and fields.get("pick") in PICK_RULES else "",
            # The work's subject (`plane:<REF>`), or '' (`work_key`).
            "subject": fields["subject"] if SUBJECT_RE.fullmatch(fields.get("subject", "")) else "",
        })
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


def restart_refunds(entries: list[dict]) -> dict:
    """The starts voided per broker restart: {the broker's start (an epoch,
    as the refund line's `restart=` field has it): how many refund lines
    name it}, from `run_entries`. A restart no run lost a start to is not
    in it; with the broker's start lines (its log's `"event":"start"`) the
    restarts that voided nothing are the rest."""
    out: dict = {}
    for entry in entries:
        if entry["kind"] == "refund" and entry.get("restart"):
            out[entry["restart"]] = out.get(entry["restart"], 0) + 1
    return out


def first_ghost(entries: list[dict], repo: str, issue: int) -> tuple[bool, dict | None]:
    """The session's ghost, kept for life: (whether the issue has a start or
    hand-over line at all, the ghost on the FIRST of them or None when that
    line is older than the field). `entries` oldest first (run_entries)."""
    for entry in entries:
        if entry["repo"] == repo and entry["issue"] == int(issue) and entry["kind"] in ("start", "handover"):
            return True, entry.get("ghost")
    return False, None


class WorkItem:
    """What the run ledger says about one (repository, issue, epoch).

    A start that was written down but whose dispatch then failed is taken
    back by a `cancel` line, so a broken dispatch cannot use up the starts.
    A fix round whose dispatch failed is taken back the same way, by a
    cancel line that names its round and is written by the run that wrote
    the round line.
    """

    def __init__(self, entries: list[dict], faulted=frozenset()):
        # `faulted`: work runs the system's own fault ended (reviewcap.system_fault): the start each spent is given
        # back, on no count, as its dispatched line names it (2026-12-24: the guards check missing from older checkouts).
        spent = {(e["run"], e["repo"], e["issue"], e["epoch"]) for e in entries if e["kind"] == "dispatched" and e.get("work") in faulted} if faulted else set()
        starts = [n for n, e in enumerate(entries) if e["kind"] == "start"]
        given = {n for n in starts if spent and (entries[n]["run"], entries[n]["repo"], entries[n]["issue"], entries[n]["epoch"]) in spent}
        # A cancel, and a refund, takes back the start it is about, never one made after it. Until 2026-12-25 it took the newest of
        # all: lab-infra#2078 had three refunds from before the lead started it again, and its next three starts counted as none.
        # A refund: a start whose reviewer could not answer, at most MAX_REFUNDS times; one a broker restart voided, on its own count
        # (MAX_RESTART_REFUNDS); one stopped before any model to wait, on a third (MAX_WAIT_REFUNDS). Past its count the newest stand.
        count = lambda e: "restart" if e.get("restart") else "waited" if e.get("waited") else ""
        kept = [n for kind, most in (("", MAX_REFUNDS), ("restart", MAX_RESTART_REFUNDS), ("waited", MAX_WAIT_REFUNDS))
                for n in [n for n, e in enumerate(entries) if e["kind"] == "refund" and count(e) == kind][-most:]]
        self.refunds = len(kept)
        came_from = {e["work"]: e["run"] for e in entries if e["kind"] == "dispatched" and e.get("work")}
        unnamed = []
        for at in sorted(kept + [n for n, e in enumerate(entries) if e["kind"] == "cancel" and not e.get("round")]):
            own = entries[at].get("parked") or (entries[at]["kind"] == "cancel" and entries[at].get("work")) or entries[at]["run"]
            for _ in came_from:                 # back over the runs that handed it on, to the tick that started it
                own = came_from.get(own, own)
            mine = [n for n in starts if entries[n]["run"] == own]
            free = [n for n in mine if n not in given][-1:]
            given.update(free)
            if not mine:
                unnamed.append(at)
            elif not free and entries[at]["kind"] == "refund":
                self.refunds -= 1               # a second line for one start explains no second run (planner `ledger_gap`)
        for at in unnamed:                      # no line says whose it is: the newest before it that still counts
            given.update([n for n in starts if n < at and n not in given][-1:])
        self.starts = [entries[n] for n in starts if n not in given]
        # Starts taken back because their run ended at its start check (planner `refused_start`): each names its run.
        self.refused = len({e["work"] for e in entries if e["kind"] == "cancel" and not e.get("round") and e.get("work")})
        self.stale = len([e for e in entries if e["kind"] == "stale"])
        # Fix rounds a work run started itself: runs of the same attempt.
        # A fix round the system's fault made (its round line is by the faulted run) counts for nothing either.
        self.rounds = [e for e in live_rounds(entries) if not (faulted and e["run"] in faulted)]
        self.accounts = {e["account"] for e in self.starts + [e for e in entries if e["kind"] in ("handover", "round")] if e["account"]}
        # Each hand-over line is one run on another account (work.py `next_account` writes one per dispatch).
        self.handovers = [e for e in entries if e["kind"] == "handover"]
        self.task = next((e["task"] for e in self.starts if e["task"]), "")
        self.fix_starts = len([e for e in self.starts if e["mode"] == "fix"])
        self.restarted = any(e["mode"] == "restart" for e in self.starts)
        # A restart was at least begun (its old pull request was closed), even
        # if the dispatch then failed and the start was taken back.
        self.restart_begun = any(entries[n]["mode"] == "restart" for n in starts)


def live_rounds(entries: list[dict]) -> list[dict]:
    """The round lines of these entries that no cancel line took back: a
    cancel by the same run, for the same round, issue and epoch."""
    taken = {(e["repo"], e["issue"], e["epoch"], e["run"], e.get("round")) for e in entries if e["kind"] == "cancel" and e.get("round")}
    return [e for e in entries if e["kind"] == "round" and (e["repo"], e["issue"], e["epoch"], e["run"], e.get("round")) not in taken]


def work_item(entries: list[dict], repo: str, issue: int, epoch: str) -> WorkItem:
    return WorkItem([e for e in entries if e["repo"] == repo and e["issue"] == int(issue) and e["epoch"] == epoch])


RUNS_BODY = (
    "Every start of an agent run, one comment per event, written by the tick before the run is dispatched "
    "(and by a run that hands its work to another Claude account or starts its next fix round, or whose stale label was cleared). The planner counts "
    "starts here, so a run cannot talk its way to more attempts. Do not edit."
)


# ------------------------------------------------------------ schedule tickets

def ticket_marker(repo: str, issue: int, run: int = 0) -> str:
    return f"<!-- agent-ticket repo={repo} issue={int(issue)} run={int(run)} -->"


def ticket_markers(body: str) -> dict[tuple[str, int], int]:
    """{(repository, issue): the schedule run that filed it}."""
    return {(m.group(1), int(m.group(2))): int(m.group(3)) for m in _TICKET.finditer(body or "")}


# ------------------------------------------------------------------- accounts

_SOURCE = re.compile(r"^(work|schedule|review) ([A-Za-z0-9._#-]{1,120})$")


# A limit's reset is believed at most this far after the report: the longest
# window is seven days.
MAX_UNTIL = timedelta(days=7, hours=1)


_SIGNED_OUT_LINE = re.compile(rf"^account ([0-9]{{1,3}}) signed out at ({_STAMP}) by (work|schedule|review) ([A-Za-z0-9._#-]{{1,120}}) run=([0-9]{{1,15}})\s*$", re.M)


def signed_out_line(account: int, when: datetime, source: str, run: int) -> str:
    """`account 1 signed out at <time> by work app#7 run=123`: the API
    refused the account's sign-in on that run (agentlib/claude_cli.py
    `signed_out`, a 401). Its own line beside the run's limit line (which
    benches the account and hands the work on): a reader of limit lines never
    sees it, and the shift doctor's `signed_out` check counts it."""
    if not _SOURCE.match(source):
        raise ValueError("bad signed-out line source")
    return f"account {int(account)} signed out at {iso(when)} by {source} run={int(run)}"


def signed_out_entries(comments: list[dict], author: str) -> list[dict]:
    """Every signed-out line by `author`: [{account, at, kind, key, run}], oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _SIGNED_OUT_LINE.finditer(comment.get("body") or ""):
            try:
                when = parse_time(match.group(2))
            except ValueError:
                continue
            out.append({"account": int(match.group(1)), "at": when, "kind": match.group(3), "key": match.group(4), "run": int(match.group(5))})
    out.sort(key=lambda e: e["at"])
    return out


def account_line(account: int, when: datetime, source: str, run: int, until: datetime | None = None) -> str:
    """`account 2 limited at <time> by work app#7 run=123 [until=<time>]`. The
    source says which run reported it: one work item's word alone does not
    bench an account for everyone. `until` is when the limit lifts, if the
    run's limit event or message said so (agentlib/usage.py)."""
    if not _SOURCE.match(source):
        raise ValueError("bad account line source")
    line = f"account {int(account)} limited at {iso(when)} by {source} run={int(run)}"
    if until is not None:
        line += f" until={iso(until)}"
    return line


def limit_reports(comments: list[dict], author: str, now: datetime, cooldown_hours: int) -> list[dict]:
    """Limit reports that still keep their account off: [{account, at, kind,
    key, run, written, until, named}]. `at` is what the line says; `written`
    is when GitHub says the comment was made; `until` is when the report
    stops counting: the line's `until` when it names one after `at` and at
    most seven days and an hour later (`named` true: the account's own
    reading of its reset), else `at` plus the cooldown (`named` false)."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _ACCOUNT.finditer(comment.get("body") or ""):
            try:
                when = parse_time(match.group(2))
                named = parse_time(match.group(6)) if match.group(6) else None
            except ValueError:
                continue
            read = named is not None and when < named <= when + MAX_UNTIL
            until = named if read else when + timedelta(hours=cooldown_hours)
            if (now - when).total_seconds() > -300 and now < until:
                written = parse_time(comment["created_at"]) if comment.get("created_at") else None
                out.append({"account": int(match.group(1)), "at": when, "kind": match.group(3), "key": match.group(4), "run": int(match.group(5)), "written": written,
                            "until": until, "named": read})
    return out


# How long GPT starts pause when the ChatGPT plan refused a run and named no
# reset (`gpt_pause_until`): at least GPT_PAUSE_MIN, at most GPT_PAUSE_MAX.
# Short, and retried: a plan that is really out for longer says so in its own
# reading (the gate's x-codex-* headers, account 0's usage lines), and the
# planner holds GPT to that reading's reset (`planner.gpt_room`,
# `gpt_rest`), so this guess only covers a refusal nothing explains
# (2026-12-10: a 12-hour guess kept the plan resting to 12:13Z the next day
# although its week reset at 00:14Z and its readings said 0% from 00:27Z).
GPT_PAUSE_MIN = timedelta(minutes=15)
GPT_PAUSE_MAX = timedelta(hours=1)
# How far back `gpt_refused_since` looks.
GPT_REFUSAL_HORIZON = timedelta(hours=48)


def gpt_refused_since(comments: list[dict], author: str, now: datetime, horizon: timedelta = GPT_REFUSAL_HORIZON) -> datetime | None:
    """When the ChatGPT plan (account 0) began refusing every GPT run: the
    earliest of its work limit lines by `author` within `horizon` that is
    newer than the last GPT run that got through (an account 0 spent line
    of a run with no limit line). None when it refused none."""
    limits = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _ACCOUNT.finditer(comment.get("body") or ""):
            if match.group(1) != "0" or match.group(3) != "work":
                continue
            try:
                when = parse_time(match.group(2))
            except ValueError:
                continue
            if now - horizon <= when <= now + timedelta(minutes=5):
                limits.append((when, int(match.group(5))))
    if not limits:
        return None
    refused = {run for _, run in limits}
    through = max((entry["at"] for entry in spent_entries(comments, author)
                   if entry["family"] == "gpt" and entry["run"] not in refused and entry["at"] is not None), default=None)
    return min((when for when, _ in limits if through is None or when > through), default=None)


def gpt_last_refusal(comments: list[dict], author: str, now: datetime, counts=lambda entry: True) -> dict | None:
    """The newest time the ChatGPT plan (account 0) refused a work run for
    its limit, whether or not its rest is over: {at, written, until (None
    when the line names none), key, run}, or None. A GPT run that got through
    after it (an account 0 spent line of a run with no limit line) means the
    plan serves again: None too. A refusal that lifts within GPT_PAUSE_MIN is
    a moment's limit (requests a minute), not the plan's, and is no answer
    here. `counts(entry)`: the caller's check of the run that wrote it, asked
    newest first and only until one counts."""
    found = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _ACCOUNT.finditer(comment.get("body") or ""):
            if match.group(1) != "0" or match.group(3) != "work":
                continue
            try:
                when, until = parse_time(match.group(2)), parse_time(match.group(6)) if match.group(6) else None
            except ValueError:
                continue
            if when > now + timedelta(minutes=5):
                continue
            found.append({"at": when, "written": parse_time(comment["created_at"]) if comment.get("created_at") else None, "until": until,
                          "key": match.group(4), "run": int(match.group(5))})
    refused = {entry["run"] for entry in found}
    through = max((entry["at"] for entry in spent_entries(comments, author)
                   if entry["family"] == "gpt" and entry["run"] not in refused and entry["at"] is not None), default=None)
    for entry in sorted(found, key=lambda e: e["at"], reverse=True):
        if through is not None and through > entry["at"]:
            return None
        if (entry["until"] is None or entry["until"] - entry["at"] >= GPT_PAUSE_MIN) and counts(entry):
            return entry
    return None


def gpt_last_served(comments: list[dict], author: str) -> datetime | None:
    """When the newest work run on the ChatGPT plan got through: an account 0
    spent line of a run with no limit line. None when there is none."""
    refused = {int(match.group(5)) for comment in comments if (comment.get("user") or {}).get("login") == author
               for match in _ACCOUNT.finditer(comment.get("body") or "") if match.group(1) == "0" and match.group(3) == "work"}
    return max((entry["at"] for entry in spent_entries(comments, author)
                if entry["family"] == "gpt" and entry["run"] not in refused and entry["at"] is not None), default=None)


def gpt_pause_until(refused_since: datetime | None, now: datetime) -> datetime:
    """When GPT starts may resume after the plan refused a run and named no
    reset: in GPT_PAUSE_MIN, or after as long again as the plan has refused
    every GPT run (`gpt_refused_since`), at most GPT_PAUSE_MAX. So refusals
    in a row back off a little (15, 15, 30, 60 minutes), and the plan is
    asked again within the hour: a reading at its cap is what keeps GPT off
    for longer (`planner.gpt_rest`), never this guess."""
    span = now - refused_since if refused_since is not None and refused_since <= now else timedelta(0)
    return now + min(max(GPT_PAUSE_MIN, span), GPT_PAUSE_MAX)


def without_answered(reports: list[dict], comments: list[dict], author: str, now: datetime) -> list[dict]:
    """The limit reports without those of a refused sign-in (`signed_out_line`)
    on an account that has answered another run since: it was never signed
    out, so it rests no longer (docs/accounts.md, "A refused sign-in")."""
    refused = {(e["account"], e["run"]) for e in signed_out_entries(comments, author)}
    if not refused:
        return reports
    answers = [(u["account"], u["run"], u["written"]) for u in usage_reports(comments, author, now) if u.get("written") is not None]
    return [r for r in reports if (r["account"], r["run"]) not in refused or r["written"] is None
            or not any(a == r["account"] and run != r["run"] and written > r["written"] for a, run, written in answers)]


def benched(reports: list[dict]) -> dict[int, datetime]:
    """Accounts that are limited for everyone: reported by a schedule or a
    review run, or by two different work items. {account: latest report}."""
    out: dict[int, datetime] = {}
    by_account: dict[int, list[dict]] = {}
    for report in reports:
        by_account.setdefault(report["account"], []).append(report)
    for account, items in by_account.items():
        work_items = {r["key"] for r in items if r["kind"] == "work"}
        if any(r["kind"] in ("schedule", "review") for r in items) or len(work_items) >= 2:
            out[account] = max(r["at"] for r in items)
    return out


def bench_until(reports: list[dict]) -> dict[int, datetime]:
    """When each account that is benched for everyone (`benched`) is used
    again: the latest `until` of its reports."""
    out: dict[int, datetime] = {}
    for account in benched(reports):
        out[account] = max(r["until"] for r in reports if r["account"] == account)
    return out


def usage_line(account: int, found: dict, run: int) -> str:
    """`account 2 usage window=seven_day utilization=0.62 resets=<time>
    run=123`: the account's binding window as a run left it, from what the
    trusted job checked (agentlib/usage.py `checked`)."""
    if not re.fullmatch(r"[a-z_]{1,40}", found["window"]) or not 0 <= found["utilization"] < 100:
        raise ValueError("bad usage line")
    return f"account {int(account)} usage window={found['window']} utilization={found['utilization']:.4f} resets={iso(found['resets_at'])} run={int(run)}"


TOKEN_KINDS = ("input", "output", "cache_read", "cache_write", "reasoning")
# The loop guard a lab run ran with (business.yml `work_local.loop_guard`; ghost's
# opencode-layer `loopGuard`), as a number on its spent line, so the shift
# doctor's `loop_guard` check can split runs before and after the switch. A
# line without it is a run from before the layer had a guard.
LOOP_GUARD_CODES = {"off": 0, "stop_first": 1, "redirect": 2}
# Work with no issue (a Plane item's, P4b 3c-2) is `issue=0 subject=plane:<REF>`; older readers skip such a line.
_SPENT = re.compile(r"^(?:account ([0-9]{1,3})|(lab)) spent run=([0-9]{1,15}) repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9})"
                    r"(?: subject=(plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}))?((?: [a-z_]{1,40}=[0-9.]{1,24}(?:-[0-9.]{1,24})?)*)\s*$", re.M)


def spent_line(account: int, run: int, repo: str, issue: int, tokens: dict | None, windows: dict | None, trial: bool = False, family: str = "",
               scout: int | None = None, counted: int | None = None, loop_guard: str = "", subject: str = "") -> str:
    """`account 2 spent run=123 repo=app issue=7 input=… output=… cache_read=…
    cache_write=… five_hour=0.4100-0.4700 seven_day=0.2000-0.2100`: what one
    run consumed, so a measurement can sum it per merged change:
    the tokens of the CLI's own usage report, where it gives one, and each
    plan window's utilization before and after the run, where it shows them.
    Its own line beside the usage line, which older readers parse strictly.
    `scout`: the size in characters of the scout's brief the writer started
    from (0: the scout was asked and gave none), so a measurement can split
    runs with and without one; absent when no scout was asked.
    `counted`: what the run counted against its token limit (cached input
    weighed at `limits.cached_input_weight`), absent when it had
    none. `loop_guard`: the lab run's loop guard mode (LOOP_GUARD_CODES),
    absent for any other run; older readers skip it (a number with no
    range is neither a token kind nor a window)."""
    if not re.fullmatch(_NAME, repo):
        raise ValueError("bad spent line")
    # The lab's own model belongs to no plan: `lab spent ...`, which no reader
    # of an account's lines (account 0 is the GPT plan) ever counts.
    who = "lab" if family == "lab" else f"account {int(account)}"
    parts = [f"{who} spent run={int(run)} repo={repo} issue={int(issue)}"]
    if subject:
        if int(issue) or not SUBJECT_RE.fullmatch(subject):
            raise ValueError("a spent line names a subject, plane:<REF>, only for work with no issue")
        parts.append(f"subject={subject}")
    for kind in TOKEN_KINDS:
        value = (tokens or {}).get(kind)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 12:
            parts.append(f"{kind}={value}")
    for window, (before, after) in sorted((windows or {}).items()):
        if not re.fullmatch(r"[a-z_]{1,40}", window) or window in TOKEN_KINDS:
            continue
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 100 for v in (before, after)):
            parts.append(f"{window}={before:.4f}-{after:.4f}")
    if isinstance(scout, int) and not isinstance(scout, bool) and 0 <= scout < 10 ** 9:
        parts.append(f"scout_brief={scout}")
    if isinstance(counted, int) and not isinstance(counted, bool) and 0 <= counted < 10 ** 12:
        parts.append(f"counted={counted}")
    if loop_guard:
        if family != "lab" or loop_guard not in LOOP_GUARD_CODES:
            raise ValueError("only a lab run's spent line names its loop guard, one of LOOP_GUARD_CODES")
        parts.append(f"loop_guard={LOOP_GUARD_CODES[loop_guard]}")
    if trial:
        parts.append("trial=1")   # a trial repository's run: a measurement leaves it out
    return " ".join(parts)


def spent_entries(comments: list[dict], author: str) -> list[dict]:
    """Every spent line by `author`: {account (None for the lab), family (claude, gpt by account 0, or lab), run, repo, issue, tokens,
    windows, scout_brief (the brief's characters, or None when no scout was asked), counted (what the run counted against its
    token limit, or None), loop_guard (a lab run's mode, or None when its line has none), trial, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _SPENT.finditer(comment.get("body") or ""):
            tokens, windows, scout, counted, guard = {}, {}, None, None, None
            modes = {code: mode for mode, code in LOOP_GUARD_CODES.items()}
            if match.group(6) and match.group(5) != "0":
                continue
            for pair in match.group(7).split():
                key, value = pair.split("=", 1)
                if key == "trial":
                    continue
                if key == "loop_guard":
                    guard = modes.get(int(value)) if value.isdigit() else None
                    continue
                if key == "scout_brief" and value.isdigit():
                    scout = int(value)
                    continue
                if key == "counted" and value.isdigit():
                    counted = int(value)
                    continue
                if key in TOKEN_KINDS and value.isdigit():
                    tokens[key] = int(value)
                elif "-" in value:
                    before, after = value.split("-", 1)
                    try:
                        windows[key] = (float(before), float(after))
                    except ValueError:
                        continue
            lab = match.group(2) == "lab"
            account = None if lab else int(match.group(1))
            out.append({"account": account, "family": "lab" if lab else "gpt" if account == 0 else "claude",
                        "run": int(match.group(3)), "repo": match.group(4), "issue": int(match.group(5)),
                        "tokens": tokens, "windows": windows, "scout_brief": scout, "counted": counted, "loop_guard": guard if lab else None,
                        "trial": "trial=1" in match.group(7).split(), "at": parse_time(comment["created_at"]) if comment.get("created_at") else None,
                        **({"subject": match.group(6)} if match.group(6) else {})})
    return out


def usage_reports(comments: list[dict], author: str, now: datetime, windows=()) -> list[dict]:
    """Usage lines whose window has not reset yet, oldest first: [{account,
    window, utilization, resets_at, run, written}]. With `windows`, only
    those window names count."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        for match in _USAGE.finditer(comment.get("body") or ""):
            try:
                resets = parse_time(match.group(4))
            except ValueError:
                continue
            if windows and match.group(2) not in windows:
                continue
            if resets <= now or resets > now + MAX_UNTIL:
                continue
            written = parse_time(comment["created_at"]) if comment.get("created_at") else None
            out.append({"account": int(match.group(1)), "window": match.group(2), "utilization": float(match.group(3)), "resets_at": resets,
                        "run": int(match.group(5)), "written": written})
    out.sort(key=lambda r: r["written"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


def benched_for(reports: list[dict], repo: str, issue: int) -> set[int]:
    """Accounts this one work item reported limited: it stays off them, so a
    limit that is real costs it no further starts."""
    return {r["account"] for r in reports if r["kind"] == "work" and r["key"] == f"{repo}#{int(issue)}"}


# ------------------------------------------------------------------ run names

def work_run_name(repo: str, issue: int, mode: str, account: int, subject: str = "") -> str:
    """work.yml's run-name: a run of a Plane item with no issue (`issue` 0)
    names its subject after `#0`; a run of an issue is named as always."""
    if subject and not int(issue):
        if not SUBJECT_RE.fullmatch(subject):
            raise ValueError("a run's subject is plane:<REF>")
        return f"work {repo}#0 {subject} {mode} a{int(account)}"
    return f"work {repo}#{int(issue)} {mode} a{int(account)}"


def review_run_name(repo: str, pr: int, sha: str) -> str:
    return f"review {repo}#{int(pr)} {sha}"


def schedule_run_name(schedule_id: str) -> str:
    return f"schedule {schedule_id}"


def parse_run_name(name: str) -> dict | None:
    """What a run in the control repo is doing, from its name."""
    name = (name or "").strip()
    match = _WORK_RUN.match(name)
    if match:
        found = {"kind": "work", "repo": match.group(1), "issue": int(match.group(2)), "mode": match.group(4), "account": int(match.group(5))}
        if match.group(3):
            if found["issue"]:
                return None          # a subject names the work only of a run with no issue
            found["subject"] = match.group(3)
        return found
    match = _REVIEW_RUN.match(name)
    if match:
        return {"kind": "review", "repo": match.group(1), "pr": int(match.group(2)), "sha": match.group(3)}
    match = _SCHEDULE_RUN.match(name)
    if match:
        return {"kind": "schedule", "id": match.group(1), **({"event": True} if match.group(2) else {}), **({"late": True} if match.group(3) else {})}
    match = _DESK_RUN.match(name)
    if match:
        return {"kind": "desk", "date": match.group(1)}
    return None


# -------------------------------------------------------------- review starts
#
# Like work starts: the tick writes one line to the run ledger BEFORE it
# dispatches a review, and a cancel line if the dispatch failed. A review run
# that dies without writing a verdict still left its start here, so the
# planner can count the ones that died without looking at the run list.

# After `run=`, a start may name the reviewer seats' ghosts (display data,
# agentlib/ghosts.py): `ghost=<gate> ghostby=<how> second=<id> secondby=<how>`.
# The line before them is exactly what it always was.
_REVIEW_START = re.compile(rf"\A<!-- agent-review-start kind=(start|cancel) repo=({_NAME}) pr=([0-9]{{1,9}}) sha=([0-9a-f]{{40}}) run=([0-9]{{1,15}})"
                           r"((?: [a-z]{1,12}=[a-z0-9_]{1,41}){0,8}) -->")


def review_start_marker(repo: str, pr: int, sha: str, run: int = 0, cancel: bool = False, gate: dict | None = None, second: dict | None = None) -> str:
    if not re.match(rf"^{_NAME}$", repo) or not _SHA.match(sha):
        raise ValueError("repo and sha must be a repository name and a full commit SHA")
    extra = [] if cancel else ghost_fields("ghost", gate) + ghost_fields("second", second)
    return (f"<!-- agent-review-start kind={'cancel' if cancel else 'start'} repo={repo} pr={int(pr)} sha={sha} run={int(run)}"
            + "".join(f" {part}" for part in extra) + " -->")


def review_starts(comments: list[dict], author: str) -> list[dict]:
    """Every review start and cancel line written by `author`, oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        match = _REVIEW_START.match(comment.get("body") or "")
        if match:
            fields = dict(pair.split("=", 1) for pair in match.group(6).split())
            out.append({
                "kind": match.group(1), "repo": match.group(2), "pr": int(match.group(3)), "sha": match.group(4), "run": int(match.group(5)),
                "at": parse_time(comment["created_at"]) if comment.get("created_at") else None,
                "ghost": _ghost_of(fields, "ghost"), "second": _ghost_of(fields, "second"),
            })
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# --------------------------------------------------------- acceptance contract
#
# The first run's acceptance contract, kept in the `Reviews` ledger when its
# commits are published, bound to the task's fingerprint. Fix runs and their
# reviews read it from here; they do not write a new one. An amendment a fix
# run proposed is recorded only once a reviewer approved the change it came
# with.

CONTRACT_KINDS = ("original", "amended")
_CONTRACT = re.compile(rf"\A<!-- agent-contract kind=(original|amended) repo=({_NAME}) issue=([0-9]{{1,9}}) task=([0-9a-f]{{32}}) run=([0-9]{{1,15}})(?: pr=[0-9]{{1,9}})? -->\n")


def contract_marker(kind: str, repo: str, issue: int, task: str, run: int = 0, pr: int = 0) -> str:
    """`pr`: the pull request the contract went out with, when there is one."""
    if kind not in CONTRACT_KINDS or not re.match(rf"^{_NAME}$", repo) or not _HASH.match(task or ""):
        raise ValueError("a contract line needs a kind, a repository name and a task fingerprint")
    return f"<!-- agent-contract kind={kind} repo={repo} issue={int(issue)} task={task} run={int(run)}" + (f" pr={int(pr)}" if pr else "") + " -->"


def contracts(comments: list[dict], author: str) -> list[dict]:
    """Every contract line written by `author`, oldest first."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = comment.get("body") or ""
        match = _CONTRACT.match(body)
        if match:
            contract_body = body[match.end():]
            out.append({
                "kind": match.group(1), "repo": match.group(2), "issue": int(match.group(3)), "task": match.group(4), "run": int(match.group(5)),
                "text": contractsource.split(contract_body)[0], "body": contract_body,
                "at": parse_time(comment["created_at"]) if comment.get("created_at") else None,
            })
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


def contract_for(entries: list[dict], repo: str, issue: int, task: str, *, executable: bool = False) -> tuple[str, str]:
    """(the contract of the latest first run, the latest amendment approved
    after it) for this repository, issue and task fingerprint; '' if none."""
    mine = [e for e in entries if e["repo"] == repo and e["issue"] == int(issue) and e["task"] == task]
    original = amended = None
    for entry in mine:
        if entry["kind"] == "original":
            original, amended = entry, None
        elif original:
            amended = entry
    def text(entry):
        if entry is None:
            return ""
        return contractsource.executable(entry.get("body", entry["text"])) if executable else entry["text"]
    return text(original), text(amended)


# ---------------------------------------------------------- decisions made
#
# The judgement calls an agent recorded in its receipt (what, why, how to
# undo), kept in the `Reviews` ledger when its change is published, for the
# founders' short list in the status feed. A display: nothing decides by it.

_DECISIONS = re.compile(rf"\A<!-- agent-decisions repo=({_NAME}) issue=([0-9]{{1,9}}) pr=([0-9]{{1,9}}) run=([0-9]{{1,15}}) -->\n")
MAX_DECISIONS = 10


def decisions_comment(repo: str, issue: int, pr: int, run: int, decided: list[dict]) -> str:
    if not re.match(rf"^{_NAME}$", repo):
        raise ValueError("a decisions line needs a repository name")
    rows = [{k: str(d.get(k) or "")[:400] for k in ("what", "why", "undo")} for d in decided[:MAX_DECISIONS]]
    # ASCII, with every character that could close the comment or make
    # markup written as an escape.
    data = json.dumps({"decisions": rows}, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040")
    return f"<!-- agent-decisions repo={repo} issue={int(issue)} pr={int(pr)} run={int(run)} -->\n{data}"


def decision_entries(comments: list[dict], author: str) -> list[dict]:
    """Every decisions line written by `author`, oldest first: [{repo,
    issue, pr, run, at, decisions: [{what, why, undo}]}]."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = comment.get("body") or ""
        match = _DECISIONS.match(body)
        if not match:
            continue
        try:
            data = json.loads(body[match.end():].split("\n", 1)[0])
        except ValueError:
            continue
        rows = data.get("decisions") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        rows = [r for r in rows[:MAX_DECISIONS] if isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("what", "why", "undo")) and r["what"]]
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "pr": int(match.group(3)), "run": int(match.group(4)),
                    "at": parse_time(comment["created_at"]) if comment.get("created_at") else None, "decisions": rows})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# ------------------------------------------------------- stored files (2b)
#
# The receipt's Media section (the files a run stored in the agent-media
# bucket, checked against the run's own prefix by receipt.parse_media), kept
# in the `Reviews` ledger by the run that stored them, so the tick can tell
# the session store (`artifact.recorded`, docs/sessions.md "Proof editions").
# A display and the source of proof editions: nothing decides by it.

_MEDIA = re.compile(rf"\A<!-- agent-media repo=({_NAME}) issue=([0-9]{{1,9}}) run=([0-9]{{1,15}}) attempt=([0-9]{{1,3}}) -->\n")
MAX_MEDIA = 40
# Where a call on the always-on desk stores its files (agentlib/desk.py STORED_RE).
_MEDIA_STORED = re.compile(r"9[0-9]{14}-[0-9]{1,3}")
_MEDIA_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){1,2}")
_MEDIA_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")


def media_comment(repo: str, issue: int, run: int, attempt: int, bucket: str, items: list[dict], stored: str = "") -> str:
    """`stored`: where a call on the always-on desk stored them, when not under this run."""
    if not re.match(rf"^{_NAME}$", repo) or not _MEDIA_BUCKET.fullmatch(bucket or ""):
        raise ValueError("a media line needs a repository name and a bucket")
    if stored and not _MEDIA_STORED.fullmatch(stored):
        raise ValueError("bad place of stored files")
    rows = [{k: item.get(k) for k in ("name", "key", "kind", "bytes", "sha256", "state", "caption") if k in item or k in ("name", "key", "kind", "bytes", "sha256")}
            for item in items[:MAX_MEDIA]]
    data = json.dumps({"bucket": bucket, "items": rows, **({"stored": stored} if stored else {})}, ensure_ascii=True, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040")
    return f"<!-- agent-media repo={repo} issue={int(issue)} run={int(run)} attempt={int(attempt)} -->\n{data}"


def media_entries(comments: list[dict], author: str) -> list[dict]:
    """Every media line written by `author`, oldest first: [{repo, issue,
    run, attempt, at, bucket, items: [{name, key, kind, bytes, sha256}]}].
    Only entries of the kit's exact shape whose key is under that run's own
    prefix (`<business>/<run>-<attempt>/<name>`), or under the one place of
    the always-on desk's call the line names: then the entry has `stored`,
    and only a run of desk-finish.yml may have written it."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = comment.get("body") or ""
        match = _MEDIA.match(body)
        if not match:
            continue
        try:
            data = json.loads(body[match.end():].split("\n", 1)[0])
        except ValueError:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("bucket"), str) or not _MEDIA_BUCKET.fullmatch(data["bucket"]) \
                or not isinstance(data.get("items"), list):
            continue
        run, attempt = int(match.group(3)), int(match.group(4))
        stored = data.get("stored") if isinstance(data.get("stored"), str) and _MEDIA_STORED.fullmatch(data["stored"]) else ""
        items = []
        for item in data["items"][:MAX_MEDIA]:
            if not isinstance(item, dict):
                continue
            name, key, size, digest = item.get("name"), item.get("key"), item.get("bytes"), item.get("sha256")
            parts = key.split("/") if isinstance(key, str) else []
            if (not isinstance(name, str) or not _MEDIA_NAME.fullmatch(name) or len(parts) != 3 or parts[1] != (stored or f"{run}-{attempt}") or parts[2] != name
                    or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", parts[0]) or not isinstance(size, int) or isinstance(size, bool) or size <= 0
                    or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                continue
            entry = {"name": name, "key": key, "kind": item.get("kind") if isinstance(item.get("kind"), str) else "file", "bytes": size, "sha256": digest}
            # A render's place in a before/after pair and its caption (`media render`), when the line has them.
            if item.get("state") in ("before", "after", "other"):
                entry["state"] = item["state"]
            if isinstance(item.get("caption"), str) and item["caption"].strip():
                entry["caption"] = " ".join(item["caption"].split())[:120]
            items.append(entry)
        if items:
            out.append({"repo": match.group(1), "issue": int(match.group(2)), "run": run, "attempt": attempt, "bucket": data["bucket"], "items": items, **({"stored": stored} if stored else {}),
                        "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# ------------------------------------------------------------------ kept work
#
# When an attempt's fix rounds run out on commits every check passed, the
# finish job keeps its agent archive (an artifact `kept-<repo>-<issue>-<attempt>`,
# KEPT_DAYS) and writes one line to the `Reviews` ledger:
#
#   <!-- agent-kept repo=app issue=7 attempt=2 run=<the run> archive=<artifact id> sha256=<archive hash>
#        head=<reviewed commit> base=<the attempt's start> contract=<digest|none> runs=<a-b-c> converging=yes|no
#        [session=<artifact id>.<SHA-256>] [pending=review|publish] -->
#   (`session`: the writer's session kept with it, docs/how-it-works.md, "The writer's session";
#   `pending=review`: no reviewer answered, the next try asks again with no writer;
#   `pending=publish`: approved, and only the publish failed for GitHub's allowance: the
#   next try publishes the agent's own archive, by its id, with no writer and no new review)
#   - [still open] <finding>        (every finding of the last review, with its state)
#
# The planner resumes a converging one once (docs/how-it-works.md, "Kept work
# and the review cap"); `prior` of that attempt is made from this line.

KEPT_DAYS = 14
# A fix round's `prior` (scripts/work.py `parse_prior`): the earlier rounds'
# runs, the archive's id and hash, the reviewed and starting commits, the contract;
# then, when the last round kept the writer's session (docs/how-it-works.md,
# "The writer's session"), `.r<that artifact's id>.<its SHA-256>`.
PRIOR_RE = re.compile(r"^((?:[0-9]{1,15}-){0,4}[0-9]{1,15})\.([0-9]{1,15})\.([0-9a-f]{64})\.([0-9a-f]{40})\.([0-9a-f]{40})\.([0-9a-f]{64}|none)"
                      r"(?:\.r([0-9]{1,15})\.([0-9a-f]{64}))?$")
KEPT_STATES = ("still open", "new", "fixed", "passed")
_KEPT = re.compile(
    r"\A<!-- agent-kept repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) attempt=([0-9]{1,3}) run=([0-9]{1,15}) archive=([0-9]{1,15}) "
    r"sha256=([0-9a-f]{64}) head=([0-9a-f]{40}) base=([0-9a-f]{40}) contract=([0-9a-f]{64}|none) runs=((?:[0-9]{1,15}-){0,4}[0-9]{1,15}) "
    r"converging=(yes|no)(?: session=([0-9]{1,15})\.([0-9a-f]{64}))?(?: pending=(review|publish))?(?: subject=(plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}))? -->"
)


def _subject_part(issue: int, subject: str) -> str:
    """A kept or parked line's last field for work with no issue (issue 0,
    a Plane item's: ` subject=plane:<REF>`); '' for an issue's."""
    if not subject:
        return ""
    if int(issue) or not SUBJECT_RE.fullmatch(subject):
        raise ValueError("a line names a subject, plane:<REF>, only for work with no issue")
    return f" subject={subject}"


def _work_name(issue: int, subject: str) -> str:
    """An artifact name's part for the work: the issue, or the item's reference."""
    return subject.split(":", 1)[1] if subject and not int(issue) and SUBJECT_RE.fullmatch(subject) else str(int(issue))


def kept_artifact_name(repo: str, issue: int, attempt: int, subject: str = "") -> str:
    return f"kept-{repo}-{_work_name(issue, subject)}-{int(attempt)}"


def kept_marker(repo: str, issue: int, attempt: int, run: int, archive: int, sha256: str, head: str, base: str, contract: str, runs: list[int],
                converging: bool, session: dict | None = None, pending_review: bool = False, pending_publish: bool = False, subject: str = "") -> str:
    """`pending_publish`: the reviewers approved these commits and only the
    publish failed, for a reason outside the change (GitHub's allowance ran
    out): the next attempt publishes them as they stand, with no writer and
    no new review (docs/how-it-works.md, "GitHub's rate limit")."""
    pending = " pending=publish" if pending_publish else " pending=review" if pending_review else ""
    line = (f"<!-- agent-kept repo={repo} issue={int(issue)} attempt={int(attempt)} run={int(run)} archive={int(archive)} sha256={sha256} head={head} "
            f"base={base} contract={contract} runs={'-'.join(str(int(r)) for r in runs)} converging={'yes' if converging else 'no'}"
            + (f" session={int(session['artifact'])}.{session['sha256']}" if session else "") + pending + _subject_part(issue, subject) + " -->")
    if not _KEPT.match(line):
        raise ValueError("bad kept line")
    return line


def kept_entries(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed kept line written by `author`, oldest first:
    {repo, issue, attempt, run, archive, sha256, head, base, contract, runs,
    converging, at, findings: [(state, text)]}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        body = str(comment.get("body") or "")
        found = _KEPT.match(body)
        if not found:
            continue
        repo, issue, attempt, run, archive, sha256, head, base, contract, runs, converging, session, session_sha, pending, subject = found.groups()
        if subject and issue != "0":
            continue
        findings = []
        for row in body.splitlines()[1:]:
            tagged = re.match(r"^- \[(still open|new|fixed|passed)\] (.+)$", row)
            if tagged:
                findings.append((tagged.group(1), tagged.group(2)))
        out.append({"repo": repo, "issue": int(issue), "attempt": int(attempt), "run": int(run), "archive": int(archive), "sha256": sha256, "head": head,
                    "base": base, "contract": contract, "runs": [int(r) for r in runs.split("-")], "converging": converging == "yes",
                    "session": {"artifact": int(session), "sha256": session_sha} if session else None,
                    # Approved work whose publish failed awaits its publish the way
                    # unreviewed work awaits its review: no writer, the kept commits.
                    "pending_review": pending in ("review", "publish"),
                    "pending_publish": pending == "publish",
                    # Held for scope reconciliation (agentlib/effectivescope.py): never carried on by a writer by itself.
                    "scope_hold": "<!-- agent-scope-hold " in body,
                    # The work's subject, for work with no issue (P4b 3c-2); '' otherwise.
                    "subject": subject or "",
                    "at": parse_time(comment["created_at"]) if comment.get("created_at") else None, "findings": findings})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# ---------------------------------------------------------------- parked runs
#
# A run that stopped on a question only a person answers (its `blocked.md`
# names the Q-n) is parked (docs/how-it-works.md, "A parked run"): the finish
# job keeps its archive (an artifact `parked-<repo>-<issue>-<attempt>`, the
# same 14 days) and the writer's session with it, and writes one line to the
# `Runs` ledger:
#
#   <!-- agent-parked repo=app issue=7 epoch=<label period> attempt=2 run=<the run> q=Q-41 archive=<artifact id>
#        sha256=<archive hash> head=<the branch's commit, or the start when none> base=<the attempt's start>
#        contract=<digest|none> runs=<a-b-c> [session=<artifact id>.<SHA-256>] -->
#
# The planner un-parks it, as a new attempt from this line, only when a
# person answered that question; `prior` of that attempt is made from it.

_PARKED = re.compile(
    r"\A<!-- agent-parked repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) epoch=(0|[0-9]{8}T[0-9]{6}Z) attempt=([0-9]{1,3}) run=([0-9]{1,15}) "
    r"q=(?:Q-([1-9][0-9]{0,15})|trial) archive=([0-9]{1,15}) sha256=([0-9a-f]{64}) head=([0-9a-f]{40}) base=([0-9a-f]{40}) contract=([0-9a-f]{64}|none) "
    r"runs=((?:[0-9]{1,15}-){0,4}[0-9]{1,15})(?: session=([0-9]{1,15})\.([0-9a-f]{64}))?(?: why=(escalate|trial))?(?: subject=(plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}))? -->"
)


def parked_artifact_name(repo: str, issue: int, attempt: int, subject: str = "") -> str:
    return f"parked-{repo}-{_work_name(issue, subject)}-{int(attempt)}"


def parked_marker(repo: str, issue: int, epoch: str, attempt: int, run: int, question: int, archive: int, sha256: str, head: str, base: str,
                  contract: str, runs: list[int], session: dict | None = None, why: str = "", subject: str = "") -> str:
    """`why=escalate`: the run escalated a decision it could not settle
    (docs/how-it-works.md, "Escalating a decision"): VECTOR's answer
    carries it on as a person's does. `why=trial`: it waits for a trial it
    asked for (agentlib/ghosttrials.py), not for a question: `question` is 0
    and the line says `q=trial`."""
    if why not in ("", "escalate", "trial") or (why == "trial") != (int(question) == 0):
        raise ValueError("bad parked reason")
    line = (f"<!-- agent-parked repo={repo} issue={int(issue)} epoch={epoch} attempt={int(attempt)} run={int(run)} q={f'Q-{int(question)}' if question else 'trial'} "
            f"archive={int(archive)} sha256={sha256} head={head} base={base} contract={contract} runs={'-'.join(str(int(r)) for r in runs)}"
            + (f" session={int(session['artifact'])}.{session['sha256']}" if session else "") + (f" why={why}" if why else "") + _subject_part(issue, subject)
            + " -->")
    if not _PARKED.match(line):
        raise ValueError("bad parked line")
    return line


def parked_entries(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed parked line written by `author`, oldest first:
    {repo, issue, epoch, attempt, run, question, archive, sha256, head, base,
    contract, runs, session, at}."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author:
            continue
        found = _PARKED.match(str(comment.get("body") or ""))
        if not found:
            continue
        repo, issue, epoch, attempt, run, question, archive, sha256, head, base, contract, runs, session, session_sha, why, subject = found.groups()
        if subject and issue != "0" or (question is None) != (why == "trial"):
            continue
        out.append({"repo": repo, "issue": int(issue), "epoch": epoch, "attempt": int(attempt), "run": int(run), "question": int(question or 0),
                    "archive": int(archive), "sha256": sha256, "head": head, "base": base, "contract": contract,
                    "runs": [int(r) for r in runs.split("-")], "session": {"artifact": int(session), "sha256": session_sha} if session else None,
                    "why": why or "", "subject": subject or "", "at": parse_time(comment["created_at"]) if comment.get("created_at") else None})
    out.sort(key=lambda e: e["at"] or datetime.min.replace(tzinfo=timezone.utc))
    return out


# ------------------------------------------- a pull request that is not ours

NOT_OURS = "<!-- agent-note not-an-agent-pull-request -->"
