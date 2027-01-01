"""Two approvals: what lets the engine merge a change to its own guarded files
(docs/security.md, "What ghosts never change"; the owner, 2026-12-21 and
2026-12-24, decisions 20261222-070000 and 20261225-010600).

A pull request in the control repository that touches a guarded path
(controlpaths.merge_guarded: gated, closed, a workflow), and none that is a
person's to merge (`person_only`: who may approve, what instructs agents),
merges by itself when two models approved exactly its head commit, with low
risk:

  * of two known families, and neither of them a family that wrote it;
  * each in its own words: an approval a rule of ours made out of a request
    for changes (`by=`) is not one;
  * and no reviewer asked for changes on that same commit: a refusal is
    answered with a new commit, never with another reading of the old one.

Both are read from the Reviews ledger. An approval counts when
github-actions[bot] wrote its line on a Reviews issue, nobody edited it, and
the run it names is ours: one of the two review workflows, on the default
branch, dispatched, alive when the line was written, and for this very pull
request (or, for a work run, for the ticket it answers). A refusal counts
whatever its run looks like, and any edited line in the part that is read
stops the merge: what was there before cannot be known.

Until Thursday, 31 December 2026, 16:00 Pacific, and for the files
controlpaths.py lists for it alone, approvals by GPT can be enough while no
second company can review (`alone`, `gpt_alone`). It ends by itself.

Three callers ask, each from GitHub as it is then:
  the planner   `pair`, over the lines its tick has checked: this month's and
                last month's, every shard;
  Act           `proven`, just before it queues the pull request;
  the queue     `queue_refusal`, by this module's `main`, run from the default
                branch's copy in an interpreter of its own, each time it looks
                at the entry and once more just before it merges.
On our own forge its lane asks `forge_refusal` the same way, through `main`:
the same rule, with the reviews from our store and the change from the lane's
own copy, and no call to GitHub. There a workflow of any other repository that
moved needs the same two approvals.
So the merge queue takes neither the planner's word nor Act's that a change is
approved, and a change to the queue itself cannot soften the check: this file
is closed, and so is the test that fails when the queue stops asking
(mergequeue/tests/test_two_approvals.py).

It stands alone: it imports the standard library, PyYAML, controlpaths.py (and
through it sanitizer.py) and github.py, all closed, and nothing else of the
engine, so no change to an open file can change what the queue decides. The
queue takes exactly those files from the default branch (`FILES`).

What it trusts: who wrote the change is the planner's word, from the run
ledger (`writers`), beside what every line of the ticket says; the planner and
Act are gated files themselves. And code on the default branch that runs with
the ledger's token could write a line: workflows are closed, and what else
runs there was reviewed.

What this does not cover: a merge the engine makes without the queue, in a
repository the queue does not serve. Nothing there asks for two approvals.

The switch is `review.gated_merge` in business.yml: `two_approvals`, or
`person`, which is also what leaving it out means. business.yml is a person's
to merge.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from . import controlpaths, sanitizer
from .github import ACTIONS_BOT, GitHub, GitHubError

__all__ = ["PERSON", "TWO", "MODES", "FILES", "FAMILIES", "REVIEW_FAMILIES", "SEATS", "too_many_wrote", "model_family", "Settings", "Pair", "Line", "settings_of", "settings_from", "read_line",
           "PLACES", "part_of_a_workflow", "own_approval", "refused", "head_checks", "alone", "pair", "asked_twice", "proven", "queue_refusal", "main", "REVIEWER_FACT"]

# What the merge queue takes from the default branch to run this: this module and all it imports.
FILES = ("scripts/agentlib/approvals.py", "scripts/agentlib/controlpaths.py", "scripts/agentlib/sanitizer.py", "scripts/agentlib/github.py")

PERSON, TWO = "person", "two_approvals"
MODES = (PERSON, TWO)
# How far before the first pull request of the commit was opened, or before the oldest approval when that is earlier, the ledger is read again
# (some 600 lines a day): a round is reviewed inside its own run before the pull request is there.
LOOK_BACK = timedelta(days=3)
OLDEST = timedelta(days=31)                      # a change with a commit older than this at its approval is not read back to its start: a person merges it
RUN_CLOCK_SLACK = timedelta(minutes=10)          # as starts.py's: the line's time and the run's are two of GitHub's clocks
LEDGER = "Reviews"
RUNS_MOST = 1000                                 # GitHub answers a search of workflow runs with no more than these
COMMITS_MOST = 100                               # each is asked about; a longer change waits for a person

# The families that write, and those that may review: Gemini reviews and never writes.
FAMILIES = ("claude", "gpt", "lab")
REVIEW_FAMILIES = FAMILIES + ("gemini",)
# Whose approval can be one of the two. Not the lab's model's: with one fault planted in each of 46 of our own changes
# (2026-12-16) it named 40% of them, Gemini 83%. It still reviews; for a gated path its word is not enough.
SEATS = ("claude", "gpt", "gemini")
# Model names of the GPT family (OpenAI's), as the gateway names them. The owner's Copilot plan serves models of every
# family under `copilot-<id>` (docs/copilot.md): the name after the prefix says the family, so a Copilot-served Claude
# is Claude and never gates a Claude-written change.
_GPT_FAMILY = re.compile(r"^(?:openai/|copilot-)?(?:gpt-|chatgpt-|codex|o[0-9])", re.IGNORECASE)
_CLAUDE_FAMILY = re.compile(r"^(?:anthropic/|copilot-)?claude", re.IGNORECASE)
_GEMINI_FAMILY = re.compile(r"^(?:google/|gemini/|copilot-)?gemini", re.IGNORECASE)

_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_LINE = re.compile(r"\A<!-- agent-review((?: [a-z]+=[A-Za-z0-9._-]+| subject=plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8})+) -->")
_ENGINE = re.compile(r"\(engine ([a-z]{1,16})\)\s*$")
_BRANCH = re.compile(r"agent/issue-([1-9][0-9]{0,8})")
_WORK_RUN = re.compile(rf"work ({_NAME})#([1-9][0-9]{{0,8}}) (?:new|fix) a[0-9]{{1,3}}")
_REVIEW_RUN = re.compile(rf"review ({_NAME})#([1-9][0-9]{{0,8}}) ([0-9a-f]{{40}})")
REVIEWER_FACT = (
    "This change touches the engine's own guarded files or a workflow, and no person merges it: with your approval and one from another model family, the system "
    "merges it by itself. So read it as the last reader. A workflow, and code that handles a login or a credential, is yours to judge like any other "
    "code. But if it would change who may approve or merge, what counts as an approval, which files need one, who or what a credential reaches, "
    "money, legal terms, whose sign-in is used, sending as a person, or how ghosts' work is scored, or would add a read of another secret, say so "
    "and rate the risk high: that is the owner's to decide.")
COMMENTS_MOST = 8              # a queue record names two lines at most; anything longer is out of shape


@dataclass(frozen=True)
class Settings:
    """What the check needs of business.yml."""
    mode: str = PERSON
    families: dict = field(default_factory=dict)      # review.model_families
    bot: str = ""                                     # bot_login: whose pull requests are the ghosts'
    builders: tuple = ()                              # builders.logins
    builder_family: str = ""                          # builders.family
    state_label: str = ""                             # labels.state: the ledgers' issues
    people: dict = field(default_factory=dict)        # sessions.forge.people: an account's number on our forge, and its login here
    org: str = ""                                     # org: whose business it is (controlpaths.py `gpt_alone`)

    @property
    def on(self) -> bool:
        return self.mode == TWO


@dataclass(frozen=True)
class Pair:
    """The two approvals: each a model and its family, and the ledger comments they are in."""
    models: tuple
    families: tuple
    comments: tuple

    @property
    def words(self) -> str:
        return " and ".join(f"{model} ({family})" for model, family in zip(self.models, self.families))


def settings_of(cfg) -> Settings:
    """From the parsed configuration (agentlib/config.py)."""
    builders = getattr(cfg, "builders", None)
    return Settings(getattr(cfg, "review_gated_merge", PERSON), dict(getattr(cfg, "review_model_families", {}) or {}), cfg.bot_login,
                    tuple(builders.logins) if builders else (), builders.family if builders else "",
                    cfg.label("state"), org=str(getattr(cfg, "org", "") or ""))


def settings_from(text: str) -> Settings:
    """From business.yml's own text: the merge queue has no parsed
    configuration. Anything out of shape is `person`."""
    import yaml
    try:
        data = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    review, builders = data.get("review"), data.get("builders")
    if not isinstance(review, dict) or review.get("gated_merge") != TWO or not isinstance(data.get("bot_login"), str) or data["bot_login"] != data["bot_login"].strip() or not data["bot_login"]:
        return Settings()
    families = review.get("model_families") or {}
    if not isinstance(families, dict):
        return Settings()
    labels = data.get("labels")
    if not isinstance(labels, dict) or not isinstance(labels.get("state"), str):
        return Settings()
    logins, family = (), ""
    if isinstance(builders, dict) and isinstance(builders.get("logins"), list) and all(isinstance(x, str) for x in builders["logins"]):
        logins, family = tuple(x for x in builders["logins"] if x.strip()), builders.get("family")
        if family not in FAMILIES:
            return Settings()           # who wrote a builder's change is not known
    sessions = data.get("sessions")
    forge = sessions.get("forge") if isinstance(sessions, dict) else None
    named = forge.get("people") if isinstance(forge, dict) else None
    named = named if isinstance(named, dict) else {}
    people = {n: login for login, n in named.items() if isinstance(login, str) and login.strip() and type(n) is int and n > 0}
    if len(people) != len(named):
        return Settings()               # one account under two names, or a line out of shape: who it is is not known
    return Settings(TWO, {str(k): str(v) for k, v in families.items()}, data["bot_login"], logins, family, labels["state"], people,
                    data["org"] if isinstance(data.get("org"), str) else "")


def model_family(model: str, families: dict | None = None) -> str:
    """A model's family: business.yml `review.model_families` first (the
    gateway's names for the lab's own models, which say nothing by their
    names), then the name (`gpt-…`, `o<n>…`, `codex…`: `gpt`; `claude…`:
    `claude`), else `unknown`. A caller compares it with a writer's family
    and treats `unknown` as that writer's own, so nothing passes on a
    reviewer whose family is not known (docs/how-it-works.md, "Which model
    writes")."""
    named = (families or {}).get(model or "")
    if named in REVIEW_FAMILIES:
        return named
    for family, names in (("gpt", _GPT_FAMILY), ("claude", _CLAUDE_FAMILY), ("gemini", _GEMINI_FAMILY)):
        if names.match(model or ""):
            return family
    return "unknown"


@dataclass(frozen=True)
class Line:
    """A verdict's line in the Reviews ledger, with the names markers.py's ReviewEntry gives the same fields."""
    repo: str
    issue: int
    sha: str
    verdict: str
    risk: str
    run: int
    at: datetime
    comment: int
    engine: str = ""
    model: str = ""
    by: str = ""
    error: str = ""
    writer: str = ""
    gate_model: str = ""
    review_context: str = ""
    gate_own: bool = False
    posted: int = 0
    subject: str = ""
    alone: int = 0                  # how many reviews by GPT it was given on under the rule that ends on 31 December 2026 (controlpaths.py `gpt_alone_said`)


def _time(text) -> datetime | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def read_line(comment: dict) -> Line | None:
    """The verdict a comment starts with, or None. A field named twice, or a
    number out of shape, makes it no verdict: `_ledger_lines` treats such a
    line about the commit as a refusal."""
    body = str(comment.get("body") or "")
    match, at = _LINE.match(body), _time(comment.get("created_at"))
    if not match or at is None or not isinstance(comment.get("id"), int):
        return None
    pairs = [part.split("=", 1) for part in match.group(1).split()]
    f = dict(pairs)
    if len(f) != len(pairs) or not _SHA.fullmatch(f.get("sha", "")) or not f.get("repo") or not re.fullmatch(r"[0-9]{1,9}", f.get("issue", "")):
        return None
    if f.get("verdict") not in ("approve", "request_changes", "unavailable") or not re.fullmatch(r"[0-9]{1,15}", f.get("run", "0")):
        return None
    rows = body.splitlines()
    engine = _ENGINE.search(rows[1]) if len(rows) > 1 else None
    named = {k: f[k] if _MODEL.fullmatch(f.get(k, "")) else "" for k in ("model", "gatemodel")}
    return Line(f["repo"], int(f["issue"]), f["sha"], f["verdict"], f.get("risk", ""), int(f.get("run", "0")), at, comment["id"], engine.group(1) if engine else "",
                named["model"], f.get("by", ""), f.get("error", ""), f.get("writer", "") if f.get("writer") in FAMILIES else "", named["gatemodel"],
                "fresh" if f.get("context") == "fresh" else "", f.get("gateown") == "yes", 1 if f.get("posted") else 0, f.get("subject", ""), controlpaths.gpt_alone_said(body))


# ------------------------------------------------------------- the two seats

def own_approval(result: dict) -> bool:
    """Did this reviewer approve with low risk in its own words? An approval
    one of our rules made of an answer (`by`) is not one."""
    return result.get("verdict") == "approve" and result.get("risk") == "low" and not result.get("error") and not result.get("by")


REFUSED = "a reviewer did not approve this exact commit"


def _approves(e) -> bool:
    """Low risk, said here and not by `ReviewEntry.mergeable`: what an ordinary
    change may merge on can widen without widening this."""
    return e.verdict == "approve" and e.risk == "low" and not e.error


def asked_twice(entries) -> bool:
    """Was this commit reviewed since the ledger's lines name their writer
    (`writer=`)? If so, one more review would say nothing new."""
    return any(getattr(e, "writer", "") and e.verdict != "unavailable" for e in entries)


def too_many_wrote(writers) -> bool:
    """Did so many families write it that no two are left to approve it? Then no review can help: one family writes it
    again (planner `one_family`, unstickplan `write_again`)."""
    wrote = {str(w or "") for w in writers or ()}
    return bool(wrote) and wrote <= set(FAMILIES) and len(set(SEATS) - wrote) < 2


def alone(paths, settings: Settings, writers, now: datetime | None = None) -> int:
    """How many approvals by GPT are enough for a change of the control repository to these files until Thursday, 31 December
    2026 (controlpaths.py `gpt_alone`); 0 when two companies must approve it."""
    return controlpaths.gpt_alone(settings.org, True, controlpaths.gpt_alone_files(paths, True), writers, now)


def pair(entries, settings: Settings, writers, gpt: int = 0) -> tuple[Pair | None, str]:
    """(the two approvals among one commit's ledger lines, '') or (None, why).
    `entries`: that commit's lines alone, checked against their runs, oldest
    first. `writers`: every family that wrote any of the change. `gpt`: how
    many approvals by GPT are enough for these files today (`alone`): then
    the pair can be one, or two of GPT's where the second is a fresh one,
    and only by a line that says it was given under that rule."""
    wrote = {str(w or "") for w in writers or ()}
    if not wrote or not wrote <= set(FAMILIES):
        return None, "the ledger does not say which model family wrote it"
    given = [e for e in entries if e.verdict != "unavailable"]
    if not all(_approves(e) for e in given):
        return None, REFUSED
    seats: list[tuple[str, str, int]] = []
    fresh = None                    # two approvals by GPT that one line holds: the gate's own, and a second asked afresh
    ruled = {e.comment for e in given if getattr(e, "alone", 0) >= gpt > 0}         # the lines given under the rule, on as many reviews
    for e in given:
        if not e.writer or e.writer not in wrote or e.posted or not e.comment:
            continue
        if e.engine in ("gate", "second") and e.model and not e.by:
            seats.append((e.model, model_family(e.model, settings.families), e.comment))
        # The gate's approval as the second reviewer's line records it: counted only where that line says it was the gate's own.
        if e.engine == "second" and e.review_context == "fresh" and e.gate_model and e.gate_own:
            seats.append((e.gate_model, model_family(e.gate_model, settings.families), e.comment))
            if e.model and not e.by and seats[-1][1] == seats[-2][1] == "gpt":
                fresh = Pair((e.gate_model, e.model), ("gpt", "gpt"), (e.comment,))
    seats = [s for s in seats if s[1] in SEATS and s[1] not in wrote]
    if not seats:
        return None, "no approval of this exact commit is by another known model family than its writer's"
    first = seats[-1]
    second = next((s for s in reversed(seats) if s[1] != first[1]), None)
    if second is None and first[1] == "gpt" and gpt == 2 and fresh and fresh.comments[0] in ruled:
        return fresh, ""
    if second is None and first[1] == "gpt" and gpt == 1 and first[2] in ruled:
        return Pair((first[0],), ("gpt",), (first[2],)), ""
    if second is None:
        return None, f"only one model family ({first[1]}) approved this exact commit"
    return Pair((second[0], first[0]), (second[1], first[1]), tuple(sorted({second[2], first[2]}))), ""


# ----------------------------------------------------- read again, from GitHub

def _ledger_lines(control: GitHub, org: str, control_repo: str, label: str, ids, opened: datetime) -> tuple[list, str]:
    """(every verdict GitHub has now in the Reviews ledger from LOOK_BACK
    before its first commit was `opened`, or before the oldest of the
    comments `ids`, until now, in every shard of those months, oldest first;
    '') or ([], why). Every one of `ids` must be among them."""
    first = None
    for comment_id in ids:
        try:
            found = control.get(f"repos/{org}/{control_repo}/issues/comments/{comment_id}")
        except GitHubError as error:
            if error.status in (404, 410):
                return [], "an approval it names is not in the ledger any more"
            raise
        at = _time((found or {}).get("created_at"))
        if at is None:
            return [], "an approval it names has no time"
        first = at if first is None else min(at, first)
    if first is None or first - opened > OLDEST:
        return [], f"it has a commit from more than {OLDEST.days} days before its approval"
    oldest = min(first, opened)
    since = oldest - LOOK_BACK
    months = {since.strftime("%Y-%m"), oldest.strftime("%Y-%m"), datetime.now(timezone.utc).strftime("%Y-%m")}
    # A shard of a month between those two is read too: any Reviews month not before the first.
    shards = [i["number"] for i in control.labelled_issues_graphql(org, control_repo, label, strict=True)
              if (i.get("user") or {}).get("login") == ACTIONS_BOT and re.fullmatch(LEDGER + r" [0-9]{4}-[0-9]{2}", i.get("title") or "")
              and i["title"][len(LEDGER) + 1:] >= min(months)]
    comments: dict = {}
    for number in sorted(shards):
        for comment in control.comments(org, control_repo, number, since=since.strftime("%Y-%m-%dT%H:%M:%SZ")):
            if (comment.get("user") or {}).get("login") == ACTIONS_BOT:
                comments[comment.get("id")] = comment
    if not set(ids) <= set(comments):
        return [], "an approval it names is not in the Reviews ledger"
    # `updated_at` is in whole seconds, and whoever may write there may edit any line: one edited in the second it was
    # written shows only in GitHub's own `lastEditedAt`.
    nodes = [comment.get("node_id") for comment in comments.values()]
    if not all(isinstance(node, str) and node for node in nodes) or control.edited_comments(nodes):
        return [], "a line of the Reviews ledger was edited since, and what it said cannot be known"
    lines = []
    for comment in sorted(comments.values(), key=lambda c: (str(c.get("created_at") or ""), c.get("id") or 0)):
        if comment.get("updated_at") and comment["updated_at"] != comment.get("created_at"):
            return [], "a line of the Reviews ledger was edited since, and what it said cannot be known"
        line = read_line(comment)
        if line is None and str(comment.get("body") or "").startswith("<!-- agent-review "):
            return [], "a verdict in the Reviews ledger cannot be read"
        if line is not None:
            lines.append(line)
    return lines, ""


def refused(lines, sha: str) -> bool:
    """Did a reviewer turn this exact commit down, in any of these lines? For
    any ticket and whatever run the line names: one the tick wrote later for
    a reviewer that had no answer names an older run, and a scope or a run
    that no longer fits makes an approval worthless, never a refusal."""
    return any(e.sha == sha and e.verdict != "unavailable" and not _approves(e) for e in lines)


def head_checks(gh: GitHub, org: str, repo: str, sha: str, runs: list) -> tuple[str, str]:
    """(what failed, what still runs) of a commit's checks, statuses and
    workflow `runs`, as GitHub has them now: a run that waits for a runner has
    no check yet. No checks at all is a failure to have any."""
    found = [(c.get("name") or "a check", c.get("conclusion") or "no result" if c.get("status") == "completed" else None) for c in gh.check_runs(org, repo, sha)]
    found += [(s.get("context") or "a status", None if s.get("state") == "pending" else s.get("state")) for s in gh.statuses(org, repo, sha)]
    found += [(f"workflow {r.get('name') or r.get('id')}", r.get("conclusion") or "no result" if r.get("status") == "completed" else None) for r in runs]
    if not found:
        return "no check ran on it", ""
    failed = sorted({str(name) for name, said in found if said is not None and said not in ("success", "neutral", "skipped")})
    running = sorted({str(name) for name, said in found if said is None})
    return ", ".join(failed)[:200], ", ".join(running)[:200]


def _ran(info: dict | None, line: Line, branch: str, repo: str, number: int, issue: int) -> bool:
    """Was this approval written by a run of ours for this very change: the
    review workflow's, about this pull request at this commit, or the work
    workflow's, about the ticket it answers; on the default branch,
    dispatched, and alive when the line was written?"""
    if not isinstance(info, dict) or info.get("id") != line.run or info.get("head_branch") != branch or info.get("event") not in ("schedule", "workflow_dispatch"):
        return False
    began, ended = _time(info.get("created_at")), _time(info.get("updated_at"))
    if began is None or line.at < began - RUN_CLOCK_SLACK:
        return False
    if info.get("status") == "completed" and (ended is None or line.at > ended + RUN_CLOCK_SLACK):
        return False
    path, title = str(info.get("path") or "").split("@")[0], str(info.get("display_title") or "")
    if path == ".github/workflows/review.yml":
        run = _REVIEW_RUN.fullmatch(title)
        return bool(run) and run.groups() == (repo, str(number), line.sha)
    if path == ".github/workflows/work.yml":
        run = _WORK_RUN.fullmatch(title)
        return bool(run and issue) and run.groups() == (repo, str(issue))
    return False


def proven(gh: GitHub, control: GitHub, org: str, control_repo: str, repo: str, number: int, sha: str, settings: Settings, ids, *,
           branch: str = "main", writers=None, paths=()) -> tuple[Pair | None, str]:
    """(the two approvals of pull request `number` at `sha`, '') or (None,
    why), read from GitHub now. `ids`: the ledger comments said to hold them.
    `writers`: every family that wrote it, by the run ledger; none named
    refuses. `paths`: every file it changes. A read GitHub does not answer raises, so the caller waits and
    does not refuse."""
    if not settings.on:
        return None, "`review.gated_merge` leaves it to a person"
    ids = list(ids or ())
    if not ids or len(ids) > COMMENTS_MOST or any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in ids):
        return None, "it names no approvals"
    wrote = {str(w) for w in writers or ()}
    if not wrote:
        return None, "it does not say which model family wrote it"
    if not _SHA.fullmatch(sha or ""):
        return None, "the head is not named by its full SHA"
    pull = gh.pull(org, repo, number)
    head = pull.get("head") or {}
    if pull.get("state") != "open" or head.get("sha") != sha:
        return None, "the pull request changed since it was approved"
    if (head.get("repo") or {}).get("full_name") != ((pull.get("base") or {}).get("repo") or {}).get("full_name"):
        return None, "it is from another repository"
    author = (pull.get("user") or {}).get("login") or ""
    if author and author in settings.builders:
        issue = 0
        wrote.add(settings.builder_family)
    elif author and author == settings.bot:
        branch_of = _BRANCH.fullmatch(head.get("ref") or "")
        if not branch_of:
            return None, "its branch names no issue, so which runs reviewed it is not known"
        issue = int(branch_of.group(1))
    else:
        return None, f"{author or 'its author'} is neither a ghost's account nor a builder's"
    listed = gh.paginate(f"repos/{org}/{repo}/pulls/{int(number)}/commits")
    commits = {str(c.get("sha") or "") for c in listed}
    if sha not in commits or len(commits) > COMMITS_MOST:
        return None, "its commits cannot be read whole"
    # The ledger is read from where its story starts: each of its commits may have been reviewed, and refused, on an
    # earlier pull request. GitHub does not name a commit's closed pull requests, but each head that was ever proposed
    # has a workflow run, with GitHub's own time. A commit's date is its writer's word, so it only ever makes the part
    # that is read longer.
    runs = {c: gh.paginate(f"repos/{org}/{repo}/actions/runs", {"head_sha": c}, key="workflow_runs") for c in sorted(commits)}
    if any(len(found) >= RUNS_MOST for found in runs.values()):
        return None, "one of its commits has more workflow runs than GitHub lists"
    times = [_time(x.get("created_at")) for x in [pull, *(r for found in runs.values() for r in found)]]
    times += [_time(((c.get("commit") or {}).get("committer") or {}).get("date")) for c in listed]
    if None in times:
        return None, "when its commits were first proposed cannot be read"
    opened = min(times)
    failed, running = head_checks(gh, org, repo, sha, runs[sha])
    if failed:
        return None, f"its head's checks are not green ({failed})"
    if running:
        # No answer yet, as when GitHub gives none: the caller waits.
        raise GitHubError(0, "GET", f"repos/{org}/{repo}/commits/{sha}/check-runs", f"its head's checks are running again ({running})")
    lines, why = _ledger_lines(control, org, control_repo, settings.state_label, ids, opened)
    if why:
        return None, why
    if refused(lines, sha):
        return None, REFUSED
    # Who wrote each of its commits that was ever a reviewed head, by that review's own line, whoever carries it now; and
    # who wrote each earlier round of its ticket.
    wrote |= {e.writer for e in lines if e.writer and (e.sha in commits or (issue and e.repo == repo and e.issue == issue))}
    # A line that names no writer (one from before they did) is known by its ticket alone, and only this change's own is.
    if any(e.sha in commits and not e.writer and (e.repo != repo or e.issue != issue or e.subject) for e in lines):
        return None, "one of its commits was reviewed for other work, and that review does not say which model family wrote it"
    entries = [e for e in lines if e.sha == sha and e.repo == repo and e.issue == issue and e.run and e.comment in ids
               and _ran(control.refresh_workflow_run(org, control_repo, e.run), e, branch, repo, number, issue)]
    return pair(entries, settings, wrote, alone(paths, settings, wrote))


def queue_refusal(gh: GitHub, org: str, control_repo: str, number: int, sha: str, ids, writers=()) -> str:
    """Why the merge queue may not merge this entry the engine queued in the
    control repository, or '': the whole rule (controlpaths.merge_refused),
    from the pull request's own files as GitHub lists them now, and for a
    gated path the two approvals. A read GitHub does not answer raises."""
    branch = gh.repo(org, control_repo).get("default_branch") or "main"
    paths, unread = controlpaths.listed_paths(gh.pull_files(org, control_repo, number))
    pull = gh.pull(org, control_repo, number)
    if (pull.get("head") or {}).get("sha") != sha:
        return "its head moved while its files were read"
    two = None
    if paths and controlpaths.needs_two(paths):
        text, _blob = gh.file_text(org, control_repo, "business.yml", branch)
        _pair, two = proven(gh, gh, org, control_repo, control_repo, number, sha, settings_from(text or ""), ids, branch=branch, writers=writers, paths=paths)
    # The hold on the pull request is read here too; the one on its issue is the queue's own last look (`held_by`).
    return controlpaths.merge_refused(control_repo, control_repo, controlpaths.labels_of(pull), set(), files=paths, unread=unread, two=two)


def _listed(value) -> list:
    """A list the queue's record names; anything else is one entry nothing accepts."""
    return value if isinstance(value, list) else [] if value is None else ["out of shape"]


# ---------------------------------------------- the same rule, on our own forge

FORGE = "forge"
PLACES = ("github", FORGE)          # where this rule answers; the forge's lane asks it only when this says so (mergequeue/forge_main.py)
A_PERSON = "A person must approve this: "
VERDICTS = "/v1/sessions/ledger/verdict"          # the account broker's: a commit's lines, from the store
OWNERS_CHANGE = "/v1/sessions/owners-change"       # the account broker's: the choice on the Schedules screen a branch is named after, from the store
_CHOSEN = re.compile(r"schedule-(?:edit|draft)/[a-z0-9][a-z0-9-]{0,80}|goals-draft/[0-9a-f]{8}")        # the engine's branches for one (jobtext.py)
MOVED_FROM = 100001                                # a repository that moved to the forge numbers its tickets from here
STORE_SCHEMA = 1
STORE_BYTES = 8 * 1024 * 1024
STORE_SECONDS = 60
_REF = re.compile(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_WROTE = re.compile(r"\A<!-- agent-run((?: [a-z]+=[A-Za-z0-9._:-]+)+) -->")
_REVIEW_WRITER = "review-report.yml"             # the workflow of a review that writes its verdict down, on the forge


class Hold(Exception):
    """Why it may not land, in words. Not an error: asking again gives the same until something changes."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _git(git_dir: str, *args: str, no: str = "") -> str:
    """What git says in the lane's own bare repository. Its words are read,
    never run. `no`: what its exit code 1 means, where that is an answer."""
    try:
        done = subprocess.run(["git", "--git-dir", git_dir, *args], capture_output=True, timeout=120, check=False,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1"})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitHubError(0, "GET", "git", f"git did not answer ({type(error).__name__})") from error
    if done.returncode == 1 and no:
        raise Hold(no)
    if done.returncode:
        raise GitHubError(0, "GET", "git", f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:120]}")
    return done.stdout.decode("utf-8", "surrogateescape")


def _paths_between(git_dir: str, old: str, new: str) -> list:
    """Every path that differs, a rename as both its names."""
    return [p for p in _git(git_dir, "diff-tree", "-r", "-z", "--no-renames", "--name-only", old, new).split("\0") if p]


def _verdicts(ask: dict, commits: list) -> dict:
    """The store's answer about these commits, through the account broker. Anything but a whole answer raises."""
    about = {"subject": ask["subject"]} if ask.get("subject") else {"issue": int(ask["issue"])} if ask.get("issue") else {"pull": int(ask["number"])}
    try:
        with open(str(ask["broker_token_file"]), encoding="utf-8") as file:
            token = file.read().strip()
        request = urllib.request.Request(str(ask["broker"]).rstrip("/") + VERDICTS, method="POST",
                                         data=json.dumps({"schema": STORE_SCHEMA, "shas": commits, "repo": ask["repo"], **about}).encode(),
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({})).open(request, timeout=STORE_SECONDS) as answer:
            raw = answer.read(STORE_BYTES + 1)
            status = answer.status
    except urllib.error.HTTPError as error:
        raise GitHubError(error.code, "POST", VERDICTS, "the store did not give the reviews of this commit") from error
    except (OSError, ValueError) as error:
        raise GitHubError(0, "POST", VERDICTS, f"the store did not answer ({type(error).__name__})") from error
    if status != 200 or len(raw) > STORE_BYTES:
        raise GitHubError(status, "POST", VERDICTS, "the store's answer is not a whole one")
    try:
        found = json.loads(raw)
    except ValueError as error:
        raise GitHubError(0, "POST", VERDICTS, "the store's answer cannot be read") from error
    if not isinstance(found, dict) or found.get("schema") != STORE_SCHEMA:
        raise Hold("the store answers in a shape this rule does not know")
    return found


def _whole(part, guards, what: str, before: datetime, whole: str = "since") -> list:
    """The lines of one ledger's part of the answer, once it says of itself
    that they are all there (`count`), first-hand from before this change was
    begun (`since`), as they were written (`intact`), and in a table its
    service can neither change nor empty (`guards`, one for the answer). Said
    by the store on each answer; never taken as given. `whole`: the field
    that says from when on the lines are all there."""
    if not isinstance(part, dict) or not isinstance(part.get("lines"), list):
        raise Hold(f"the store does not give {what}")
    lines, since = part["lines"], _time(part.get(whole))
    if not isinstance(guards, dict) or any(guards.get(k) is not False for k in ("update", "delete", "truncate")):
        raise Hold(f"the store does not prove that nobody can change {what}")
    if part.get("count") != len(lines) or isinstance(part.get("count"), bool):
        raise Hold(f"the store did not give all of {what}")
    if since is None or since > before:
        raise Hold(f"{what} may go back further than what the store holds whole")
    keys = set()
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("body"), str) or not isinstance(line.get("key"), str) or not isinstance(line.get("writer"), dict) \
                or _time(line.get("at")) is None or line["key"] in keys:
            raise Hold(f"a line of {what} is out of shape")
        if line.get("intact") is not True:
            raise Hold(f"a line of {what} is not as it was written")
        keys.add(line["key"])
    return lines


def _wrote(lines: list, repo: str, issues: set, subject: str) -> set:
    """Every family the run ledger's lines name as a writer for this ticket, under any number it ever had."""
    families = set()
    for line in lines:
        found = _WROTE.match(line["body"])
        pairs = [part.split("=", 1) for part in found.group(1).split()] if found else []
        f = dict(pairs)
        if not found or len(f) != len(pairs):
            raise Hold("a line that says who wrote it cannot be read")
        if f.get("repo") == repo and f.get("kind") in ("start", "handover", "round") and (f.get("subject") == subject if subject else f.get("issue") in issues):
            families.add(f.get("family", "claude"))
    return families


def _not_a_builders(ask: dict, settings: Settings) -> str:
    """Why a change with no ticket is not known to be a builder's, or ''.
    A builder's account counts as `builders.family` because main's
    business.yml says so, never because the change does, and by its number on
    the forge: a name can be changed. Everybody who ever pushed to the branch
    must be one (a ghost of another family may push there too)."""
    builder = lambda n: type(n) is int and settings.people.get(n) is not None and settings.people[n] in settings.builders
    if not settings.builder_family or not builder(ask.get("opened_by")):
        return "it names no ticket, and no builder's account opened it, so who wrote it is not known."
    pushed = ask.get("pushed_by")
    if not isinstance(pushed, list) or not pushed:
        raise Hold("who pushed to its branch is not known")
    if not all(builder(n) for n in pushed):
        return "somebody else than a builder pushed to its branch, so who wrote it is not known."
    return ""


def _asked_by_an_owner(ask: dict) -> dict:
    """What the store has of the owner's choice this branch is named after, through the account broker. Anything but a whole
    answer about this very branch raises."""
    try:
        with open(str(ask["broker_token_file"]), encoding="utf-8") as file:
            token = file.read().strip()
        request = urllib.request.Request(str(ask["broker"]).rstrip("/") + OWNERS_CHANGE, method="POST",
                                         data=json.dumps({"schema": STORE_SCHEMA, "repo": ask["repo"], "branch": ask["branch"]}).encode(),
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({})).open(request, timeout=STORE_SECONDS) as answer:
            raw, status = answer.read(65537), answer.status
    except urllib.error.HTTPError as error:
        raise GitHubError(error.code, "POST", OWNERS_CHANGE, "the store did not say what the owner chose") from error
    except (OSError, ValueError) as error:
        raise GitHubError(0, "POST", OWNERS_CHANGE, f"the store did not answer ({type(error).__name__})") from error
    try:
        found = json.loads(raw) if status == 200 and len(raw) <= 65536 else None
    except ValueError:
        found = None
    if not isinstance(found, dict) or found.get("schema") != STORE_SCHEMA or found.get("branch") != ask["branch"] or "choice" not in found:
        raise Hold("what the store has of the owner's choice cannot be read")
    return found


def _not_an_owners(ask: dict, settings: Settings, git_dir: str, base: str, main_: str, sha: str, landing: str) -> str:
    """Why a change with no ticket is not known to be exactly what an owner chose on the Schedules screen, or '' (docs/security.md, "What
    an owner chose, on the lab's forge"). A ticket, a comment, a label or the pull request's words never count: the choice is read from the store, by the
    choice the branch is named after, and the job's file is made again here from main's own (jobtext.py) and compared byte by byte."""
    if not settings.bot or type(ask.get("opened_by")) is not int or settings.people.get(ask["opened_by"]) != settings.bot:
        return "it names no ticket, and it is not known that the engine opened it for an owner."
    pushed = ask.get("pushed_by")
    if not isinstance(pushed, list) or not pushed:
        raise Hold("who pushed to its branch is not known")
    if any(type(n) is not int or settings.people.get(n) != settings.bot for n in pushed):
        return "somebody else than the engine pushed to its branch."
    try:
        from . import jobtext               # not one of FILES: GitHub's queue never gets here
    except ImportError as error:
        raise Hold("what makes a job's file again is not here") from error
    choice = _asked_by_an_owner(ask)["choice"]
    if not str(ask["branch"]).startswith("schedule-edit/"):
        return _not_a_yes(choice, git_dir, base, main_, sha, landing, jobtext)
    if choice is None:
        return "the store knows no owner's choice of its branch's name."
    detail = choice.get("detail") if isinstance(choice, dict) else None
    if not isinstance(detail, dict) or not isinstance(detail.get("from"), dict) or choice.get("kind") not in jobtext.KINDS:
        raise Hold("what the store has of the owner's choice cannot be read")
    if choice.get("owner") is not True or choice.get("own_hand") is not True:
        return "the choice was not made by an owner of this company, signed in as themselves."
    if choice.get("newest") is not True:
        return "a later choice for the same job is there."
    if choice.get("state") != "queued":
        return "the choice is not waiting any more, and one choice lands one change."
    kind, new = choice["kind"], choice["kind"] in ("duplicate_job", "add_job")
    if jobtext.branch_of(detail["job"], choice["id"]) != ask["branch"]:
        raise Hold("the store answered about another choice")
    source = f"templates/schedules/{detail.get('template') or detail['job']}.md" if kind == "add_job" else jobtext.path_of(detail["job"])
    current = _file(git_dir, main_, source)
    if current is None:
        return f"`{source}` is not on main any more."
    if kind in ("edit_job", "remove_job") and not jobtext.still(detail["from"], current):
        return "the job on main is not the one they were shown any more."
    try:
        job, text = jobtext.after(kind, detail, current)
    except jobtext.TextError as error:
        return f"what they chose cannot be made from main: {error}."
    more, said = jobtext.switched_on(text, None if new else current), detail.get("confirmed")
    words = said.get("words") if isinstance(said, dict) else None
    if more and not (isinstance(words, list) and len(words) == len(more) and all(isinstance(line, str) and line for line in words)
                     and said.get("sha256") == jobtext.confirmation(detail, words)):
        return f"the store does not have the words the owner confirmed for `{more[0]}`."
    path = jobtext.path_of(job)
    if (_file(git_dir, main_, path) is not None) is new:
        return f"`{path}` is on main already." if new else f"`{path}` is not on main any more."
    changed = _git(git_dir, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", base, sha).split("\0")
    modes = (":000000 100644" if new else ":100644 000000" if text is None else ":100644 100644")
    if len(changed) != 3 or changed[1] != path or not changed[0].startswith(modes + " "):
        return f"it changes something else than `{path}`."
    if any(_file(git_dir, at, path) != text for at in (sha, landing) if at):
        return f"`{path}` in it is not what they chose."
    return ""


def _not_a_yes(draft, git_dir: str, base: str, main_: str, sha: str, landing: str, jobtext) -> str:
    """The same of a job, or of the goals, that VECTOR drafted: an owner said yes to exactly this file, which the broker kept in the store
    when it opened the pull request, before they were asked. A job that may do more than a drafted one is a person's."""
    if draft is None:
        return "the store has kept no draft of its branch's name."
    if not isinstance(draft, dict) or draft.get("kind") != "draft" or not isinstance(draft.get("path"), str) \
            or not re.fullmatch(r"schedules/[a-z0-9][a-z0-9-]{0,48}\.md|goals\.md", draft["path"]) or not isinstance(draft.get("sha256"), str):
        raise Hold("what the store has of the draft cannot be read")
    if draft.get("yes") is not True or draft.get("owner") is not True or draft.get("own_hand") is not True:
        return "no owner of this company, signed in as themselves, said yes to it."
    if draft.get("newest") is not True:
        return "a later draft of the same file is there."
    if draft.get("whole") is not True:
        return "it changes more than their card could show."
    path, was = draft["path"], draft.get("was")
    if _blob(git_dir, main_, path) != was:
        return f"`{path}` on main is not the one it was drafted from any more."
    changed = _git(git_dir, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", base, sha).split("\0")
    if len(changed) != 3 or changed[1] != path or not changed[0].startswith((":000000 100644 " if was is None else ":100644 100644 ")):
        return f"it changes something else than `{path}`."
    text = _file(git_dir, sha, path)
    if text is None or hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest() != draft["sha256"] or landing and _file(git_dir, landing, path) != text:
        return f"`{path}` in it is not what they said yes to."
    if path == "goals.md":
        return ""
    if not isinstance(draft.get("shown"), dict):
        raise Hold("what the card said of the job cannot be read")
    current = _file(git_dir, main_, path)
    more = jobtext.more_than_a_draft_may(text, current) or jobtext.not_as_shown(draft["shown"], path[10:-3], text, current)
    return f"{more}." if more else ""


def _blob(git_dir: str, sha: str, path: str) -> str | None:
    """A plain file's blob at this commit, or None when there is none."""
    entry = _git(git_dir, "ls-tree", "-z", "--full-tree", sha, "--", path).split("\0")[0]
    return entry.split()[2] if entry else None


def _file(git_dir: str, sha: str, path: str) -> str | None:
    """A plain file's text at this commit, or None when there is none."""
    entry = _git(git_dir, "ls-tree", "-z", "--full-tree", sha, "--", path).split("\0")[0]
    if not entry:
        return None
    if not entry.startswith("100644 blob ") or entry.split("\t", 1)[-1] != path:
        raise Hold(f"`{path}` is not a plain file")
    return _git(git_dir, "cat-file", "blob", entry.split()[2])


def _ran_there(row: dict, line: Line, repo: str, number: int) -> bool:
    """Was this approval written by a review on the forge that was started for
    this pull request at this very commit? The verdict of the run that wrote
    the change can refuse it and never approves it here. The broker proved the run's identity (workflow, default
    branch, how it was started) before it took the line; what it was started
    for is `started`, from the chain that started it. Without it: no. Nor a
    line copied from GitHub (`gh-<comment id>`): its `writer` is the run that
    copied it, and what GitHub's copy said before that is not known."""
    writer = row["writer"]
    if not row["key"].startswith("st-") or row.get("copied"):
        return False
    if writer.get("place") != FORGE or writer.get("workflow") != _REVIEW_WRITER or type(writer.get("run")) is not int or writer["run"] != line.run or not line.run:
        return False
    run = _REVIEW_RUN.fullmatch(str(writer.get("started") or ""))
    return bool(run) and run.groups() == (repo, str(number), line.sha)


def _persons(ask: dict, repo: str) -> tuple:
    """The files of this other repository that decide who may approve: the control repository's word, on its own main (business.yml
    `review.person_merges`), never that repository's. One nobody can read is no answer."""
    rules = ask.get("rules")
    if not isinstance(rules, dict) or not _SHA.fullmatch(str(rules.get("main"))):
        raise Hold("whose settings count is not said")
    import yaml
    try:
        data = yaml.safe_load(_git(str(rules["git_dir"]), "show", f"{rules['main']}:business.yml"))
        return controlpaths.persons_elsewhere(data["review"].get("person_merges")).get(repo.lower(), ())
    except (yaml.YAMLError, ValueError, AttributeError, KeyError, TypeError) as error:
        raise Hold("which of its files only a person merges cannot be read from the control repository's settings") from error


def _elsewhere(path: str) -> str:
    """Why a person must approve a change of this file in any other repository than the control one, or '': it instructs agents."""
    if not path.strip() or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in path) or "\\" in path or "`" in path or len(path) > 1024:
        return "it changes a file whose name is out of shape"
    return f"`{path[:200]}` instructs agents" if sanitizer.steering_path(path.lower()) else ""


def part_of_a_workflow(path: str) -> bool:
    """Is this file part of what the forge runs? Two approvals land a change of one, in every repository (our reading
    of the owner's yes of 2026-12-24, decision 20261225-010600). The forge runs the workflows of the first folder there is of .forgejo, .gitea and .github, and none of
    the others, so one file more can switch every check off or stand in for it. A bare name is a link, a submodule or a
    file in the folder's place."""
    low = path.lower()
    folders = (".github", ".forgejo", ".gitea")
    top, inside = (low.split("/") + [""])[:2]
    # Of the forge's own two folders, all; of .github also the actions its workflows are made of.
    return controlpaths.workflow_file(low) or top in folders and (top != folders[0] or inside == "actions")


NO_COMMITS = f"it has no commit of its own, or more than {COMMITS_MOST}."


def _nameless(issue: int, subject: str, builders: bool) -> str:
    """Why nobody can say who wrote a change that two approvals would land, or who held it, by its ticket; or ''."""
    if issue and issue < MOVED_FROM:
        return f"its ticket #{issue} is one from before the move, and a hold on it cannot be read here."
    if issue and subject or subject and not _REF.fullmatch(subject) or not builders and not issue and not subject:
        return "it names no ticket, so who wrote it is not known."
    return ""


def forge_refusal(ask: dict) -> str:
    """Why the lab forge's lane may not land this change, or '' (docs/security.md,
    "Two approvals", "On our forge"). The lane asks it of every repository that
    moved. Of another than the control one it says which files and holds are a
    person's, and asks for the two approvals of a workflow; for the rest the
    lane asks for that one's approval itself.
    The same rule as `queue_refusal`, with no call to GitHub: the commits and
    files from the lane's own bare repository, the reviews and who wrote it
    from the store. Asked before the test and again just before it lands."""
    repo, control, git_dir = str(ask["repo"]), str(ask["control"]), str(ask["git_dir"])
    main_, sha, landing = str(ask["main"]), str(ask["reviewed"]), str(ask.get("landing") or "")
    issue, subject, number = 0 if ask.get("issue") is None else ask["issue"], "" if ask.get("subject") is None else ask["subject"], ask["number"]
    if type(issue) is not int or type(number) is not int or issue < 0 or number <= 0:
        raise Hold("its number, or its ticket's, is not a whole number")
    if not isinstance(subject, str):
        raise Hold("its ticket is not named by a text")
    control_one = repo.lower() == control.lower()
    if not all(_SHA.fullmatch(s) for s in [main_, sha, *([landing] if landing else [])]):
        raise Hold("a commit is not named by its full SHA")
    builders = ask.get("issue") is None and ask.get("subject") is None         # says that it has none; 0 and "" say nothing
    nameless = _nameless(issue, subject, builders)
    if control_one and nameless:
        return f"{A_PERSON}{nameless}"
    base = _git(git_dir, "merge-base", main_, sha).strip()
    commits = _git(git_dir, "rev-list", f"--max-count={COMMITS_MOST + 1}", sha, f"^{main_}").split()
    if control_one and (sha not in commits or len(commits) > COMMITS_MOST):
        return f"{A_PERSON}{NO_COMMITS}"
    paths = set(_paths_between(git_dir, base, sha)) | {str(p) for p in _listed(ask.get("paths"))}
    if landing:
        # What lands is this change on that main and nothing else, whatever the lane says of it.
        tree = _git(git_dir, "merge-tree", "--write-tree", main_, sha, no="it does not merge cleanly with main").split("\n", 1)[0].strip()
        if _git(git_dir, "rev-parse", f"{landing}^{{tree}}").strip() != tree \
                or set(_git(git_dir, "rev-parse", f"{landing}^@").split()) not in ({main_}, {main_, sha}):
            raise Hold("what would land is not this change on that main")
        paths |= set(_paths_between(git_dir, main_, landing))
    # Elsewhere a ticket from before the move is one the lane cannot read: the engine read its hold when it asked for the landing.
    old = not control_one and 0 < issue < MOVED_FROM and ask.get("issue_labels") is None
    labels = [ask.get("pull_labels"), [] if old or builders and ask.get("issue_labels") is None else ask.get("issue_labels")]
    if any(not isinstance(given, list) or not all(isinstance(label, str) for label in given) for given in labels):
        raise Hold("its labels, and its ticket's, are not known")
    held = controlpaths.held(set(labels[0]), set(labels[1]))
    if held:
        return f"{A_PERSON}{held}."
    if not control_one:
        persons = _persons(ask, repo)
        why = next(filter(None, (_elsewhere(path) or controlpaths.person_there(persons, path) for path in sorted(paths))), "")
        if why:
            return f"{A_PERSON}{why}."
        if not any(map(part_of_a_workflow, paths)):
            return ""
        why = nameless or (NO_COMMITS if sha not in commits or len(commits) > COMMITS_MOST else "")
        if why:
            return f"{A_PERSON}it changes a workflow, and {why}"
    two = not control_one or controlpaths.needs_two(sorted(paths))
    if not two:
        why = controlpaths.merge_refused(control, control, set(), set(), files=sorted(paths))
        if why or not builders:
            return f"{A_PERSON}{why}" if why else ""
    rules = ask.get("rules")            # another control repository's change: this one's own main as the lane has it, {git_dir, main}
    if rules is None:
        settings = settings_from(_git(git_dir, "show", f"{main_}:business.yml"))
    elif not isinstance(rules, dict) or not _SHA.fullmatch(str(rules.get("main"))):
        raise Hold("whose settings count is not named by a full SHA")
    else:
        settings = settings_from(_git(str(rules["git_dir"]), "show", f"{rules['main']}:business.yml"))
    if not settings.on:
        return f"{A_PERSON}`review.gated_merge` leaves it to one."
    if builders and not two and _CHOSEN.fullmatch(str(ask.get("branch") or "")):
        why = _not_an_owners(ask, settings, git_dir, base, main_, sha, landing)
        return f"{A_PERSON}{why}" if why else ""          # then the lane asks for its one approval itself
    if builders:
        why = _not_a_builders(ask, settings)
        if why:
            return f"{A_PERSON}{why}"
    times = [datetime.fromtimestamp(int(t), timezone.utc) for t in _git(git_dir, "show", "-s", "--format=%ct", *commits).split()]
    opened = _time(ask.get("opened"))
    if opened is None or len(times) != len(commits):
        raise Hold("when it was first proposed is not known")
    if builders:
        # A builder may carry a ghost's commits on: the list of pushes does not show it, their signatures do.
        names = _git(git_dir, "show", "-s", "--format=%an%n%cn%n%ae%n%ce", *commits).split("\n")
        if any(settings.bot in name for name in names):
            return f"{A_PERSON}a builder carried on a ghost's commits, so who wrote all of it is not known."
    if not two:
        return ""                       # an ordinary one, by a builder: the lane asks for its one approval itself
    first = min([opened, *times])
    found = _verdicts(ask, sorted(commits))
    ticket = found.get("ticket") if not builders else {"made": ask["opened"], "was": None}      # a builder's has none: its account says who wrote it
    made = _time(ticket.get("made")) if isinstance(ticket, dict) and "was" in ticket else None
    if isinstance(ticket, dict) and issue and "made" in ticket and ticket["made"] is None and "was" in ticket and ticket["was"] is None:
        made = _time(ask.get("ticket_made"))        # one that never moved, says the store: the forge itself knows when it was made
    if made is None or not (ticket["was"] is None or type(ticket["was"]) is int and ticket["was"] > 0):
        raise Hold("the store does not say when its ticket was made, or under which number")
    given = _whole(found, found.get("guards"), "the reviews of this commit", first)
    starts = [] if builders else _whole(found.get("starts"), found.get("guards"), "who wrote it", min(first, made), "covers")       # anyone may have written for it from its first day on
    if not isinstance(found.get("revokes"), list) or any(not isinstance(r, dict) or r.get("key") not in {line["key"] for line in given} for r in found["revokes"]):
        raise Hold("a review was taken back, and the store does not say which")
    revoked = {r["key"] for r in found["revokes"]}
    rows = dict(enumerate(sorted(given, key=lambda r: r["at"]), 1))       # a stable sort: the store's own order within a second
    lines = [read_line({"id": n, "body": row["body"], "created_at": row["at"]}) for n, row in rows.items()]
    if None in lines:
        raise Hold("a review in the store cannot be read")
    if refused(lines, sha):             # one taken back still refuses: a new commit is the answer to a refusal
        raise Hold(REFUSED)
    here = lambda e: e.repo == repo and (e.subject == subject if subject else e.issue == issue and not e.subject)
    before = lambda e: ticket["was"] is not None and e.repo == repo and e.issue == ticket["was"]        # as GitHub numbered it: it names writers, never an approval
    named = {settings.builder_family} if builders else _wrote(starts, repo, {str(n) for n in (issue, ticket["was"]) if n}, subject)
    if not named:
        raise Hold("the store does not say which model family wrote it")
    wrote = named | {str(w) for w in _listed(ask.get("writers"))} | {e.writer for e in lines if e.writer and (e.sha in commits or not builders and (here(e) or before(e)))}
    if any(e.sha in commits and not e.writer and (builders or not here(e)) for e in lines):        # a builder's review names no pull request in its line
        raise Hold("one of its commits was reviewed for other work, and that review does not say which model family wrote it")
    if too_many_wrote(wrote):
        return f"{A_PERSON}{', '.join(sorted(wrote))} wrote parts of it, so no two other model families are left to approve it."
    entries = [e for e in lines if e.sha == sha and here(e) and rows[e.comment]["key"] not in revoked and _ran_there(rows[e.comment], e, repo, number)]
    _pair, why = pair(entries, settings, wrote, alone(paths, settings, wrote) if control_one else 0)
    if why:
        raise Hold(why)
    return ""


def main() -> int:
    """One question from the merge queue on stdin, the answer on stdout, both
    JSON: {token, api, org, control, number, sha, comments, writers} to {why}, or
    {status, error} for a read GitHub did not answer. The token is on stdin so
    that it is in no argument, file or log. With `place: forge` the question is
    the lab forge's lane's (`forge_refusal`), answered the same way."""
    try:
        ask = json.load(sys.stdin)
        if ask.get("place") == FORGE:
            try:
                print(json.dumps({"why": forge_refusal(ask)}))
            except Hold as hold:
                print(json.dumps({"why": f"Its two approvals are not proven: {hold}. It is asked again."}))
            except (KeyError, TypeError, ValueError) as error:
                print(json.dumps({"why": f"Its two approvals are not proven: the question is out of shape ({type(error).__name__})."}))
            return 0
        if ask.get("place"):
            print(json.dumps({"why": "the question names a place this rule does not know"}))
            return 0
        # The queue asks this of the one repository whose pull request it is about to merge on GitHub, from a folder with nothing but
        # `FILES` in it: no projects.yml there says where a repository lives, and it is not this rule's question.
        GitHub.moved = SimpleNamespace(none=True)
        gh = GitHub(ask["token"], api=ask["api"], limit_wait=0)
        answer = {"why": queue_refusal(gh, ask["org"], ask["control"], int(ask["number"]), str(ask["sha"]), _listed(ask.get("comments")), _listed(ask.get("writers")))}
    except GitHubError as error:
        answer = {"status": int(error.status), "error": str(error.message)[:200]}
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
