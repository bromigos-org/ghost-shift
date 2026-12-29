"""The incremental Plan's memory of each issue, and its shadow (the
architecture note's section 10, "The incremental Plan").

Every tick reads, for each open issue that matters, the same per-issue facts
it read ten minutes before: who wrote it and its comments (`issue_trust`),
its comments, the issue itself, its label events and its edit history.
None of those can change unless the issue's `updated_at` does (a comment, a
label, an edit, closing, assigning), so a tick that remembered them could
take them from memory for every issue the lists give with the same
`updated_at`. On 2026-12-14 that was about 220 of a Plan's 600 calls.

This module is the memory and the check of that idea, before anything
relies on it:

* `Objects`: per issue, the `updated_at` this tick's list gave and the
  SHA-256 of each per-issue answer, carried to the next tick in the
  plan-kept file. Digests only: the plan-kept artifact holds no target
  repository's titles, bodies or comments, and a digest is none
  of those.
* `Incremental`: wraps the planner's client, learns each issue's
  `updated_at` from the open item lists, and for each per-issue read it
  makes, compares the fresh answer's digest with the kept one when the
  issue's `updated_at` is the kept one: `same` or `differ`, by kind, or
  `late` (below).
* The since-list (shadow only, one call a repository): the issues and pull
  requests updated since the tick before's list, merged into that list's
  numbers and `updated_at`, compared with this tick's whole list. An
  incremental Plan would read that one page instead of every page.

Every read still goes to GitHub, and every decision is made from GitHub's
answer: in `shadow` and in `off` this changes no call and no decision. The
cost line carries the counts (`incr_*`), and the log names up to five
issues whose answer differed. Answering from memory (`on`) needs the
answers themselves, which for a target repository must stay in the lab;
`on` answers a per-issue read from the tick before's answer, which the
tick's own steps keep in the lab (scripts/plan_answers.py; the store's
plan_answer, never an artifact), when the issue's `updated_at` is still the
same and the answer's digest is its own; each issue is still read afresh on
one tick in six (`resync_due`), and the kinds in
`plan.incremental_skip` always go to GitHub.

GitHub's answer can trail the change it shows. The 8 differences of the
shadow's first day (14 December 2026) were all GitHub's, none memory's:

* three: the 40-issue GraphQL batch gave an issue's label events hours
  behind (at 08:31Z one still ended at 00:32Z, while GitHub dates them, and
  the issue's `updated_at`, to 03:46Z), each later tick a few more;
* three: the same events, read from REST one tick (the batch could not
  answer them whole) and from the batch the next;
* two: a label and a comment made between a tick's list and its read of
  the issue.

So the events are compared as the planner reads them (`project`), and for
the answers GitHub only adds to (`GROWS`) a difference whose only change is
items added to the tick before's answer, each dated no later than the
issue's `updated_at` (GitHub caught up) or within SETTLE before this read
(made during the tick), is `late`, not `differ`. Anything else still
differs. In `on`, an answer the tick before read within SETTLE of the
issue's `updated_at` is not used: the read goes to GitHub.

The label events' differences of 17 December 2026 (control#4334: 16 of 113
ticks, issue_events 31): a batch answer behind GitHub that still explains
the issue's labels, because the events it misses change no label now (a
title's rename, a label put on and taken off again), read on a tick after
one that read the events whole: fewer events, with no move of
`updated_at`. GitHub only adds those events, so the planner's batch
(agentlib/batchreads.py `Batched.memory`) asks REST for an issue whose
batch answer holds fewer than the tick before read (`events_floor`); the
log counts them (`behind`). Then the planner, the shadow and what `on`
keeps are what a full read gives.

Changes made while the tick itself reads (control#4334, 17 December 2026: 16
of 113 ticks differed): an issue read whose own `updated_at` is not the one
the tick's list gave moved between the list and the read, and is `late`
(`_moved`); a since-list item GitHub dates at or after the moment the
tick's whole list began may or may not be in that list,
and is left out of the since-list comparison on both sides.

An issue's comments, comment by comment (control#5465). The
issue's `updated_at` is not a whole version key for its comments: an edit or
a deletion need not move it, and a command withdrawn between the list and
its use (an `agent-preflight: start` override, an `agent-reviews-reset:`
line, a size hold, a merge-queue record) would still be served from memory.
So in `on` a comments read (the whole list, never one with `since`) comes
from memory only when, besides the rules above:

* GitHub's repository-wide comment list since the tick before's list, less
  LIST_MARGIN (`changed_comments`, one call a repository a tick, read when a
  comments read first needs it) shows no comment of the issue written or
  edited since, and could be read whole (fewer than COMMENT_CHANGES_MOST);
* this tick's issue list gives the issue as many comments as the kept answer
  holds: a deletion is in no list of changes, and lowers that count;
* the kept answer holds nothing a command reader acts on (COMMAND: any
  `agent-<word>:` line, the engine's and the merge queue's records, a
  too-large record). So every command reader acts on GitHub's answer: a
  command memory holds is read again, and one written since is a change.

Who wrote what (`issue_trust`) and who edited the body (`issue_edits`), the
permission reads, always come from GitHub (ALWAYS_GITHUB), whatever
`plan.incremental_skip` says, and are never kept in the lab. In the shadow
the rule is judged too (`comment_rule`): the cost line's
`incr_comments=<same>/<differ>/<asked of GitHub>`.

The engine's pull request reads have their own shadow, judged by the lab's
event bus rather than an `updated_at` (agentlib/prshadow.py, `Pulls`):
carried and counted with these (`Objects.pulls`, the cost line's `prs_*`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone

from . import batchreads, checkshadow, prshadow

__all__ = ["Objects", "Incremental", "KINDS", "for_config", "mode"]

# AGENTS_PLAN_INCREMENTAL: off (the default), shadow, on.
MODES = ("off", "shadow", "on")
# The per-issue reads whose answer cannot change while the issue's
# `updated_at` does not, as the planner's client names them.
KINDS = ("issue_trust", "comments", "issue", "issue_events", "issue_edits")
# What is carried: the issues read most recently, at most this many, and
# this many bytes of the section.
OBJECTS_MOST = 5000
OBJECTS_BYTES = 4 * 1024 * 1024
# How many differing issues the log names.
MOST_NAMED = 5
# The since-list reads back this far before the tick before's list, for
# GitHub's clock and its lists' lag. 15 minutes until 2026-12-24: run
# 50971353589 (22 December) had one since-list differ with no per-issue read
# differing, likely a list behind a change dated more than 15 minutes before
# it (control#5369, ticket 4615; tests/test_incremental_list_margin.py). With a
# 10-minute tick the since-list covers about 40 minutes, within its one page.
LIST_MARGIN = 30 * 60
# A since-list this long may have left items out: not compared.
LIST_PAGE = 100
# Repositories whose open list is carried, at most.
LISTS_MOST = 200
# In `on`, no answer is used once it is this old, whatever its issue's updated_at says: an hour, less the two minutes GitHub may
# have given it before the read (agentlib/readahead.py ASK_KEEPS). Each carries when GitHub gave it, however often it was used since.
AGE_MOST = 3600 - 120
# And each issue is read afresh from GitHub on one tick in this many (by its name, so the ticks share those reads out). That alone
# bounds nothing: a tick that starts late misses its slot. In the 49 hours to 2026-12-23 some slots had no whole Plan for 5 to 8 hours.
RESYNC_TICKS = 6
TICK_SECONDS = 600
# GitHub settles within this: the Plan's whole run (plan.py PLAN_HARD_SECONDS,
# 13 minutes and 20 s since 2026-12-27, and the alarm's minute after it), between its list and its
# last per-issue read, and GitHub's clock, as LIST_MARGIN.
SETTLE = 15 * 60
# The per-issue answers GitHub only adds to, oldest first: where their items
# are (None: the answer itself is the list) and the field that dates each.
# A body's edit history is newest first, and is not one.
GROWS = {"issue_events": (None, "created_at"), "comments": (None, "created_at"), "issue_trust": ("comments", "created_at")}
# The answers this tick read, for the lab (scripts/plan_answers.py keep), at most.
ANSWERS_MOST = 20000
# The permission reads: who wrote the issue and its comments, and who edited
# its body. Never answered from memory, whatever `plan.incremental_skip` says,
# and never kept in the lab (control#5465).
ALWAYS_GITHUB = ("issue_trust", "issue_edits")
# The comment-level invalidation (control#5465): the repository's comments
# written or edited since the tick before's list, at most this many (3 pages,
# as GitHub.repo_comments reads); a list this long may have left some out, and
# nothing of that repository's comments comes from memory.
COMMENT_CHANGES_MOST = 300
# What a command reader acts on, in a comment's body: a person's command line
# (`agent-preflight: start`, `agent-reviews-reset:`, `agent-may-edit:`, any
# `agent-<word>:`), the engine's own records (`<!-- agent-...`, the merge
# queue's `<!-- merge-queue`, VECTOR's pin `<!-- builder-queue`, the lab forge's `<!-- forge-...`) and a run's
# too-large record. An answer holding one is always read from GitHub, so no
# command is acted on from memory: one withdrawn since (edited away or
# deleted) is never served. Broad on purpose: a false match costs one call.
COMMAND = re.compile(r"agent-[a-z][a-z-]*\s*:|<!--\s*(?:agent-|merge-queue|builder-queue|forge-)|too large: split the task", re.IGNORECASE)
_ISSUE_URL = re.compile(r"/issues/([0-9]{1,10})\Z")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}\Z")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_KEY = re.compile(r"[a-z_]{1,20}(\|[^\s]{0,200})?\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def mode(cfg=None) -> str:
    """The tick's mode: business.yml's `plan.incremental` (Config
    `plan_incremental`), unless the repository variable
    AGENTS_PLAN_INCREMENTAL says off, shadow or on, which overrides it for a
    while. Anything else is off."""
    value = (os.environ.get("AGENTS_PLAN_INCREMENTAL") or "").strip().lower()
    if value in MODES:
        return value
    configured = getattr(cfg, "plan_incremental", "off") if cfg is not None else "off"
    return configured if configured in MODES else "off"


def skipped(cfg=None) -> set:
    """The kinds always read from GitHub in `on`: business.yml's
    `plan.incremental_skip`, and AGENTS_PLAN_INCREMENTAL_SKIP (comma-separated)
    beside it."""
    named = {k.strip() for k in (os.environ.get("AGENTS_PLAN_INCREMENTAL_SKIP") or "").split(",")}
    return {k for k in (named | set(getattr(cfg, "plan_incremental_skip", ()) or ())) if k in KINDS + prshadow.PR_KINDS + checkshadow.CHECK_KINDS}


def pulls_mode(cfg=None) -> str:
    """The engine's pull request reads (agentlib/prshadow.py): business.yml's
    `plan.incremental_pulls` (shadow by default), but off whenever the
    incremental Plan is. Never on (agentlib/config.py says why)."""
    if mode(cfg) == "off":
        return "off"
    return "off" if cfg is not None and getattr(cfg, "plan_incremental_pulls", "shadow") == "off" else "shadow"


def checks_mode(cfg=None) -> str:
    """The check reads (agentlib/checkshadow.py): business.yml's
    `plan.incremental_checks` (shadow by default), but off whenever the
    incremental Plan is."""
    if mode(cfg) == "off":
        return "off"
    configured = getattr(cfg, "plan_incremental_checks", "shadow") if cfg is not None else "shadow"
    return configured if configured in MODES else "shadow"


def answers_needed(cfg=None) -> bool:
    """Whether the tick before's answers come from the lab this tick: when
    any kind of read may be answered from memory."""
    return mode(cfg) == "on" or pulls_mode(cfg) == "on" or checks_mode(cfg) == "on"


def resync_due(repo: str, number: int, now: float) -> bool:
    """Is this the issue's tick to be read afresh (one in RESYNC_TICKS)?"""
    slot = int(hashlib.sha256(f"{repo}#{number}".encode("utf-8")).hexdigest()[:8], 16) % RESYNC_TICKS
    return int(now // TICK_SECONDS) % RESYNC_TICKS == slot


def digest(answer) -> str:
    text = json.dumps(answer, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def kept_answer(entry):
    """A kept answer of the tick before (`Objects.answers_old`) as an
    object, or None when it cannot be had: kept as its JSON text since
    2026-12-23 (all 3,244 parsed held 188 MiB of Plan's memory, and a tick
    uses about 200), parsed afresh at each use. One whose text does not
    parse is not kept, and its read is asked of GitHub; never an empty
    answer. One kept as an object (a test's, or carried within one process)
    is that object. The caller checks its digest before it uses it."""
    if not isinstance(entry, dict):
        return None
    if "answer" in entry:
        return entry["answer"]
    try:
        return json.loads(entry["text"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return None


def project(kind: str, answer):
    """What the planner reads of an answer, which the shadow compares. An
    issue's events come from the GraphQL batch (agentlib/batchreads.py),
    shaped as REST gives the fields the planner reads, or from REST itself
    when the batch cannot answer the issue whole: the same events either
    way. So they are compared as the batch gives them: the label and title
    events, who made each and when, the label or the rename. Every other
    answer is compared whole (itself)."""
    if kind != "issue_events" or not isinstance(answer, list):
        return answer
    out = []
    for event in answer:
        if not isinstance(event, dict) or event.get("event") not in ("labeled", "unlabeled", "renamed"):
            continue
        item = {"event": event["event"], "actor": {"login": (event.get("actor") or {}).get("login") or ""}, "created_at": event.get("created_at")}
        if event["event"] == "renamed":
            item["rename"] = {"from": (event.get("rename") or {}).get("from"), "to": (event.get("rename") or {}).get("to")}
        else:
            item["label"] = {"name": (event.get("label") or {}).get("name")}
        out.append(item)
    return out


def items_of(kind: str, answer):
    """The items of an answer GitHub only adds to (GROWS), or None."""
    if kind not in GROWS:
        return None
    field = GROWS[kind][0]
    found = answer if field is None else (answer.get(field) if isinstance(answer, dict) else None)
    return found if isinstance(found, list) else None


def cut(kind: str, answer, count: int):
    """`answer` with its first `count` items alone (GROWS)."""
    field = GROWS[kind][0]
    return answer[:count] if field is None else {**answer, field: answer[field][:count]}


def seconds(stamp) -> float | None:
    """GitHub's `2026-12-14T08:31:37Z` as unix seconds, or None."""
    if not isinstance(stamp, str) or not _STAMP.match(stamp):
        return None
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def read_key(kind: str, rest: tuple, kwargs: dict) -> str:
    """A read's key within its issue: the kind, and any argument after the
    owner, the repository and the number (a `since`, a page)."""
    extra = [str(a) for a in rest] + [f"{k}={kwargs[k]}" for k in sorted(kwargs)]
    return kind + ("|" + ",".join(extra).replace(" ", "") if extra else "")


class Objects:
    def __init__(self, old: dict | None = None):
        # (repo, number) -> {"updated_at": str, "reads": {key: sha256},
        # "counts": {key: items}} (the items of the answers in GROWS).
        self.old: dict = dict(old or {})
        self.new: dict = {}
        # What this tick's lists gave: (repo, number) -> updated_at.
        self.listed: dict = {}
        # The shadow's counts: kind -> [same, differ]; and the differing issues.
        self.kinds: dict = {}
        # kind -> the reads that differed only by what GitHub had not yet
        # given the tick before (`late`).
        self.late: dict = {}
        self.differing: list = []
        # For each named differing read of an answer GitHub only adds to,
        # its item count the tick before and now (control#4334).
        self.differing_counts: list = []
        # The issues whose batch answer of label events held fewer than the
        # tick before read, and went to REST (batchreads.py `Batched.memory`).
        self.behind: list = []
        self._seen: set = set()
        # The open lists, numbers and updated_at only: repo -> {"listed_at":
        # unix seconds, "open": {number: updated_at}}; the tick before's and
        # this one's. The since-list shadow's counts, [same, differ, not
        # compared], and the repositories whose merged list differed.
        self.lists_old: dict = {}
        self.lists_new: dict = {}
        self.list_counts = [0, 0, 0]
        self.list_differing: list = []
        # The answers themselves (scripts/plan_answers.py: kept in the lab,
        # never in an artifact): the tick before's, (repo, number, key) ->
        # {"updated_at", "sha256", "answer"}, and this tick's, when kept.
        self.answers_old: dict = {}
        self.answers_new: dict = {}
        self.keep_answers = False
        self.unkept, self.unkept_repos = frozenset(), frozenset()     # always read from GitHub (Incremental)
        # In `on`: reads answered from the tick before's answers.
        self.answered: dict = {}
        # The comment-level invalidation (control#5465): each listed issue's
        # comment count, as this tick's list gave it (the deletion signal);
        # the read of a repository's comments written or edited since the
        # tick before's list ((repo, since) -> list; set by Incremental), and
        # what it gave, once a tick: repo -> {number: {comment id:
        # updated_at}}, or None when it could not be read whole.
        self.listed_comments: dict = {}
        self.comment_reader = None
        self.comment_changes: dict = {}
        # The rule's own shadow: "same" and "differ" for comments reads it
        # would have answered from memory, "unread", "changed", "count" and
        # "command" for those it would have asked of GitHub; and up to
        # MOST_NAMED of the differing ones by name.
        self.comment_rule: dict = {}
        self.comment_rule_differing: list = []
        # The engine's pull request reads, judged by the bus (prshadow.py),
        # and the check reads (checkshadow.py).
        self.pulls = prshadow.Pulls()
        self.checks = checkshadow.Checks()

    # ------------------------------------------------------------ this tick

    def note_listed(self, repo: str, items) -> None:
        for item in items or []:
            if isinstance(item, dict) and isinstance(item.get("number"), int) and isinstance(item.get("updated_at"), str):
                self.listed[(repo, item["number"])] = item["updated_at"]
                count = item.get("comments")
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                    self.listed_comments[(repo, item["number"])] = count
                else:
                    self.listed_comments.pop((repo, item["number"]), None)

    def observe(self, kind: str, repo: str, number, rest: tuple, kwargs: dict, answer, compare: bool = True, now: float | None = None,
                given: float | None = None) -> None:
        """A per-issue read and GitHub's answer to it, read at `now` (`given`:
        when GitHub gave it, if it is one from memory): kept as
        a digest, and compared with the tick before's when nothing of the
        issue moved."""
        try:
            number = int(number)
        except (TypeError, ValueError):
            return
        updated = self.listed.get((repo, number))
        if updated is None:
            return  # no list gave it this tick: nothing says whether it changed
        # The answer's own digest (its integrity, in the lab), and the
        # digest of what the planner reads of it, which is compared.
        key, own = read_key(kind, rest, kwargs), digest(answer)
        seen = project(kind, answer)
        found = own if seen is answer else digest(seen)
        entry = self.new.get((repo, number))
        if entry is None or entry["updated_at"] != updated:
            entry = self.new[(repo, number)] = {"updated_at": updated, "reads": {}, "counts": {}, "given": {}}
        items = items_of(kind, seen)
        # An issue whose own updated_at is not the listed one is not kept
        # under the listed one: one older is behind GitHub, and `on` would
        # give it again on the next tick (control#4334).
        moved = self._moved(kind, answer, updated)
        if moved:
            entry["reads"].pop(key, None)
            entry["counts"].pop(key, None)
            entry["given"].pop(key, None)
            self.answers_new.pop((repo, number, key), None)
        else:
            entry["reads"][key] = found
            entry["given"][key] = int(given if given is not None else time.time() if now is None else now)
            if items is not None:
                entry["counts"][key] = len(items)
            else:
                entry["counts"].pop(key, None)
            if self.keep_answers and kind not in self.unkept and repo.lower() not in self.unkept_repos and len(self.answers_new) < ANSWERS_MOST:
                self.answers_new[(repo, number, key)] = {"updated_at": updated, "sha256": own, "answer": answer}
        if not compare or (repo, number, key) in self._seen:
            return
        self._seen.add((repo, number, key))
        old = self.old.get((repo, number))
        if not old or old["updated_at"] != updated or key not in old["reads"]:
            return
        if key == "comments" and self.comment_reader is not None:
            self._rule_shadow(repo, number, answer, old, own, found)
        # A digest carried from before the comparison was of what the planner
        # reads is the whole answer's: the same answer is the same.
        if old["reads"][key] in (found, own):
            self.kinds.setdefault(kind, [0, 0])[0] += 1
        elif moved or self._late(kind, seen, items, (old.get("counts") or {}).get(key), old["reads"][key], updated,
                        time.time() if now is None else now):
            self.late[kind] = self.late.get(kind, 0) + 1
        else:
            self.kinds.setdefault(kind, [0, 0])[1] += 1
            if len(self.differing) < MOST_NAMED:
                self.differing.append(f"{repo}#{number} {kind}")
                count = (old.get("counts") or {}).get(key)
                if items is not None and isinstance(count, int):
                    self.differing_counts.append(f"{repo}#{number} {kind} {count} then {len(items)}")

    # ------------------------------------------------------------ comments, by comment

    def changed_comments(self, repo: str) -> dict | None:
        """{issue number: {comment id: updated_at}} of the repository's
        comments written or edited since the tick before's list, less
        LIST_MARGIN (GitHub's repository-wide list with `since`, one call a
        repository a tick); None when there is no list of the tick before to
        read from, no reader, or the read failed, came back out of shape or
        may have left some out (COMMENT_CHANGES_MOST)."""
        if repo in self.comment_changes:
            return self.comment_changes[repo]
        self.comment_changes[repo] = None
        since = self.since_for(repo)
        if since is None or self.comment_reader is None:
            return None
        try:
            found = self.comment_reader(repo, since)
        except Exception:  # noqa: BLE001 - any doubt: nothing of the repository's comments from memory
            return None
        if not isinstance(found, list) or len(found) >= COMMENT_CHANGES_MOST:
            return None
        out: dict = {}
        for comment in found:
            where = _ISSUE_URL.search(str(comment.get("issue_url") or "")) if isinstance(comment, dict) else None
            if where is None or not isinstance(comment.get("id"), int) or isinstance(comment["id"], bool):
                return None
            out.setdefault(int(where.group(1)), {})[comment["id"]] = comment.get("updated_at")
        self.comment_changes[repo] = out
        return out

    def comments_unchanged(self, repo: str, number: int, kept_count) -> str:
        """Why an issue's comments as the tick before read them (`kept_count`
        of them) may not be what GitHub gives now, or '' when nothing says
        they changed: `unread` (the repository's changes could not be read
        whole), `changed` (a comment of the issue was written or edited since
        the tick before's list), `count` (this tick's list gives the issue
        another number of comments: one was deleted, or no count)."""
        changes = self.changed_comments(repo)
        if changes is None:
            return "unread"
        if number in changes:
            return "changed"
        count = self.listed_comments.get((repo, number))
        if count is None or not isinstance(kept_count, int) or count != kept_count:
            return "count"
        return ""

    @staticmethod
    def commands(answer) -> bool:
        """Does a comments answer hold anything a command reader acts on
        (COMMAND)? Anything out of shape counts as yes."""
        if not isinstance(answer, list):
            return True
        return any(not isinstance(c, dict) or COMMAND.search(str(c.get("body") or "")) for c in answer)

    def _rule_shadow(self, repo: str, number: int, answer, old: dict, own: str, found: str) -> None:
        """In the shadow: would the comment-level rule have answered this
        comments read from memory, and as GitHub just did? A difference is
        counted whenever the answer is not the tick before's, GitHub's
        catching up included: the rule is judged strictly."""
        why = self.comments_unchanged(repo, number, (old.get("counts") or {}).get("comments"))
        if not why and self.commands(answer):
            why = "command"
        if why:
            self.comment_rule[why] = self.comment_rule.get(why, 0) + 1
        elif old["reads"]["comments"] in (found, own):
            self.comment_rule["same"] = self.comment_rule.get("same", 0) + 1
        else:
            self.comment_rule["differ"] = self.comment_rule.get("differ", 0) + 1
            if len(self.comment_rule_differing) < MOST_NAMED:
                self.comment_rule_differing.append(f"{repo}#{number}")

    def events_floor(self, repo: str, number) -> int | None:
        """How many label and title events the tick before read of this
        issue, when this tick's list gives it the same updated_at; else
        None. GitHub only adds those events, so an answer with fewer is
        behind (control#4334)."""
        updated = self.listed.get((repo, int(number)))
        old = self.old.get((repo, int(number)))
        if updated is None or not old or old["updated_at"] != updated:
            return None
        count = (old.get("counts") or {}).get("issue_events")
        return count if isinstance(count, int) and not isinstance(count, bool) else None

    def note_behind(self, repo: str, number) -> None:
        self.behind.append(f"{repo}#{int(number)}")

    @staticmethod
    def _moved(kind, answer, updated) -> bool:
        """Is GitHub's fresh answer an issue whose own `updated_at` is not
        the one this tick's list gave? Then the issue moved between the list
        and the read (or GitHub answered behind its list): the next tick's
        list carries its new `updated_at`, so it is not one memory would have
        answered wrong (control#4334)."""
        if kind != "issue" or not isinstance(answer, dict):
            return False
        own = answer.get("updated_at")
        return isinstance(own, str) and bool(_STAMP.match(own)) and own != updated

    @staticmethod
    def _late(kind, answer, items, count, kept, updated, now) -> bool:
        """Is GitHub's fresh answer the kept one with items added, each dated
        no later than the issue's `updated_at` (GitHub had not yet given
        them) or within SETTLE before `now` (made during the tick)?"""
        if items is None or not isinstance(count, int) or count >= len(items) or digest(cut(kind, answer, count)) != kept:
            return False
        field, listed = GROWS[kind][1], seconds(updated)
        for item in items[count:]:
            when = seconds(item.get(field)) if isinstance(item, dict) else None
            if when is None or listed is None or not (when <= listed or when >= now - SETTLE):
                return False
        return True

    def note_list(self, repo: str, items, listed_at: float) -> None:
        """This tick's whole open list of `repo` (numbers and updated_at)."""
        found = {i["number"]: i["updated_at"] for i in items or [] if isinstance(i, dict) and isinstance(i.get("number"), int)
                 and not isinstance(i["number"], bool) and isinstance(i.get("updated_at"), str) and _STAMP.match(i["updated_at"])}
        self.lists_new[repo] = {"listed_at": int(listed_at), "open": found}

    def since_for(self, repo: str) -> str | None:
        """When the since-list of `repo` reads from: the tick before's list,
        less the margin; None when there is none to merge into."""
        old = self.lists_old.get(repo)
        if not old:
            return None
        return datetime.fromtimestamp(old["listed_at"] - LIST_MARGIN, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def compare_list(self, repo: str, changed) -> None:
        """The tick before's open list of `repo` with the since-list merged
        in (an item open now replaces its row, a closed one leaves), against
        this tick's whole list."""
        old, new = self.lists_old.get(repo), self.lists_new.get(repo)
        if not old or not new or not isinstance(changed, list) or len(changed) >= LIST_PAGE:
            self.list_counts[2] += 1
            return
        merged, whole = dict(old["open"]), dict(new["open"])
        during = set()
        for item in changed:
            if not isinstance(item, dict) or not isinstance(item.get("number"), int):
                self.list_counts[2] += 1
                return
            if item.get("state") == "open":
                merged[item["number"]] = item.get("updated_at")
            else:
                merged.pop(item["number"], None)
            # Changed after this tick's whole list began: the whole list,
            # read before the since-list, may or may not show it.
            when = seconds(item.get("updated_at"))
            if when is not None and when >= new["listed_at"]:
                during.add(item["number"])
        for number in during:
            merged.pop(number, None)
            whole.pop(number, None)
        if merged == whole:
            self.list_counts[0] += 1
        else:
            self.list_counts[1] += 1
            if len(self.list_differing) < MOST_NAMED:
                gone, extra = set(whole) - set(merged), set(merged) - set(whole)
                moved = {n for n in set(merged) & set(whole) if merged[n] != whole[n]}
                self.list_differing.append(f"{repo} ({len(gone)} missing, {len(extra)} extra, {len(moved)} moved)")

    def from_memory(self, kind: str, repo: str, number, rest: tuple, kwargs: dict, now: float):
        """In `on`: the tick before's answer to this read, when this tick's
        list gives the issue the same updated_at as that answer's, its digest
        is its answer's, it was read SETTLE after the issue's `updated_at`,
        GitHub gave it no more than AGE_MOST ago, and it is not the issue's
        tick to be read afresh; else None (ask GitHub)."""
        if kind in ALWAYS_GITHUB:
            return None
        try:
            number = int(number)
        except (TypeError, ValueError):
            return None
        updated = self.listed.get((repo, number))
        kept = self.answers_old.get((repo, number, read_key(kind, rest, kwargs)))
        if updated is None or kept is None or kept["updated_at"] != updated or resync_due(repo, number, now):
            return None
        given = self.given(kind, repo, number, rest, kwargs)
        if given is None or not 0 <= now - given <= AGE_MOST:       # one kept without its time is too old
            return None
        # Not an answer read before GitHub settled: the tick before listed
        # the repository (and so read the issue after) at least SETTLE after
        # the issue's `updated_at`.
        before, changed = self.lists_old.get(repo), seconds(updated)
        if before is None or changed is None or before["listed_at"] - changed < SETTLE:
            return None
        answer = kept_answer(kept)          # the digest checked before anything uses it
        if answer is None or digest(answer) != kept["sha256"]:
            return None
        # Nor one that is not known to be what the tick before read: the lab's
        # copy of a kind that was always asked of GitHub until now is days old.
        last = ((self.old.get((repo, number)) or {}).get("reads") or {}).get(read_key(kind, rest, kwargs))
        if last not in (kept["sha256"], digest(project(kind, answer))):
            return None
        if self._moved(kind, answer, updated):
            return None
        # An issue's comments: only their whole list, and only when nothing
        # says a comment was written, edited or deleted since, and none holds
        # what a command reader acts on (control#5465).
        if kind == "comments" and (read_key(kind, rest, kwargs) != "comments" or self.commands(answer)
                                   or self.comments_unchanged(repo, number, len(answer))):
            return None
        self.answered[kind] = self.answered.get(kind, 0) + 1
        return json.loads(json.dumps(answer))

    def given(self, kind: str, repo: str, number, rest: tuple, kwargs: dict) -> int | None:
        """When GitHub gave the answer the tick before had to this read, or None when that isn't known."""
        return ((self.old.get((repo, int(number))) or {}).get("given") or {}).get(read_key(kind, rest, kwargs))

    def load_answers(self, document) -> str:
        """The tick before's answers as scripts/plan_answers.py fetch left
        them: {"answers": [{repo, number, key, updated_at, sha256, answer}]}.
        Each whose digest is not its answer's is left out; each other is kept
        as its JSON text (`kept_answer` parses it at each use). Why none, or ''."""
        if not isinstance(document, dict) or not isinstance(document.get("answers"), list):
            return "no answers from the lab"
        for item in document["answers"]:
            try:
                if (isinstance(item, dict) and isinstance(item.get("repo"), str) and _REPO.match(item["repo"]) and isinstance(item.get("number"), int)
                        and isinstance(item.get("key"), str) and _KEY.match(item["key"]) and isinstance(item.get("updated_at"), str)
                        and _STAMP.match(item["updated_at"]) and item.get("sha256") == digest(item.get("answer"))):
                    self.answers_old[(item["repo"], item["number"], item["key"])] = {
                        "updated_at": item["updated_at"], "sha256": item["sha256"], "text": json.dumps(item["answer"], separators=(",", ":"))}
            except (TypeError, ValueError):
                continue
        return ""

    def dump_answers(self) -> dict:
        """This tick's answers, for the lab."""
        return {"answers": [{"repo": repo, "number": number, "key": key, **entry}
                            for (repo, number, key), entry in sorted(self.answers_new.items(), key=lambda kv: kv[0])]}

    # ------------------------------------------------------------ the counts

    def same(self) -> int:
        return sum(c[0] for c in self.kinds.values())

    def differ(self) -> int:
        return sum(c[1] for c in self.kinds.values())

    def lated(self) -> int:
        return sum(self.late.values())

    def fields(self, how: str) -> dict:
        """For the cost line (agentlib/plancost.py `with_incremental`)."""
        out = {"mode": how, "same": self.same(), "differ": self.differ(), "late": self.lated(), "objects": len(self.new),
               "kinds": {kind: list(counts) for kind, counts in sorted(self.kinds.items())},
               "lists": list(self.list_counts), "answered": sum(self.answered.values())}
        if self.late:
            out["late_kinds"] = dict(sorted(self.late.items()))
        # Which reads differed, by name (repository, number and kind; never an answer), for the log line: the
        # shadow's whole point is to say why, and until 2026-12-22 these names were kept and never printed.
        if self.differing:
            out["named"] = list(self.differing[:MOST_NAMED])
        if self.differing_counts:
            out["named_counts"] = list(self.differing_counts[:MOST_NAMED])
        if self.list_differing:
            out["lists_named"] = list(self.list_differing[:MOST_NAMED])
        if self.comment_rule:
            out["comments_rule"] = dict(sorted(self.comment_rule.items()))
            if self.comment_rule_differing:
                out["comments_rule_named"] = list(self.comment_rule_differing[:MOST_NAMED])
        if self.pulls.compare:
            out["prs"] = self.pulls.fields()
        if self.checks.compare:
            out["checks"] = self.checks.fields()
        return out

    def nothing_given(self, how: str) -> str:
        """The tick's report's line when `on` answered nothing from memory, or
        ''. 22 December 2026 it was on for hours and had never worked."""
        if how != "on" or self.answered or self.pulls.answered or self.checks.answered:
            return ""
        could = sum(same + differ for kind, (same, differ) in self.kinds.items() if kind not in self.unkept)
        return (f"The Plan's memory gave nothing this tick: {len(self.answers_old)} answer(s) came from the lab, and GitHub was asked for "
                f"{could} read(s) of issues that had not moved.")

    def words(self, how: str) -> str:
        return self._words(how) + self.pulls.words() + self.checks.words()

    def _words(self, how: str) -> str:
        behind = ""
        if self.behind:
            behind = (f" {len(self.behind)} batch answer(s) with fewer events than the tick before, read from REST: "
                      + ", ".join(self.behind[:MOST_NAMED]) + ".")
        if not self.kinds and not self.late:
            return f"Incremental Plan ({how}): {len(self.new)} issue(s) remembered for the next tick; none to compare this tick." + behind
        each = ", ".join(f"{kind} {s} same/{d} differ" for kind, (s, d) in sorted(self.kinds.items()))
        out = (f"Incremental Plan ({how}): of the per-issue reads of issues whose updated_at did not move, {self.same()} answered as the tick "
               f"before and {self.differ()} differently ({each}); {self.same() + self.differ() + self.lated()} call(s) memory could have answered.")
        if self.late:
            out += (f" Late (GitHub's answer added what it dates before the issue's updated_at, or within {SETTLE // 60} minutes of the read, or an issue read with another updated_at than its list gave): "
                    + ", ".join(f"{kind} {n}" for kind, n in sorted(self.late.items())) + ".")
        if self.differing:
            out += " Differing: " + ", ".join(self.differing) + "."
        if self.differing_counts:
            out += " Item counts of those GitHub only adds to: " + ", ".join(self.differing_counts) + "."
        same, differ, skipped = self.list_counts
        if same or differ or skipped:
            out += (f" Since-lists: {same} repositories' merged lists the same as the whole list, {differ} different, {skipped} not compared"
                    + (" (" + "; ".join(self.list_differing) + ")" if self.list_differing else "") + ".")
        return out + self.rule_words() + behind

    def rule_words(self) -> str:
        """The comment-level rule's shadow, for the log, or ''."""
        if not self.comment_rule:
            return ""
        rule = self.comment_rule
        refused = ", ".join(f"{why} {rule[why]}" for why in ("unread", "changed", "count", "command") if rule.get(why))
        return (f" Comments by comment: {rule.get('same', 0)} read(s) the rule would have answered from memory as GitHub did, "
                f"{rule.get('differ', 0)} differently" + (f" ({', '.join(self.comment_rule_differing)})" if self.comment_rule_differing else "")
                + (f"; asked of GitHub: {refused}" if refused else "") + ".")

    # ------------------------------------------------------------ between ticks

    def dump(self) -> dict:
        """The issues read this tick, the newest `updated_at` first, within
        OBJECTS_MOST and OBJECTS_BYTES; with the section's own digest."""
        rows, size = [], 0
        for (repo, number), entry in sorted(self.new.items(), key=lambda kv: (kv[1]["updated_at"], kv[0]), reverse=True)[:OBJECTS_MOST]:
            row = {"repo": repo, "number": number, "updated_at": entry["updated_at"], "reads": dict(sorted(entry["reads"].items()))}
            if entry.get("counts"):
                row["counts"] = dict(sorted(entry["counts"].items()))
            if entry.get("given"):
                row["given"] = dict(sorted(entry["given"].items()))
            size += len(json.dumps(row, separators=(",", ":")))
            if size > OBJECTS_BYTES:
                break
            rows.append(row)
        rows.sort(key=lambda r: (r["repo"], r["number"]))
        lists = {repo: {"listed_at": entry["listed_at"], "open": {str(n): u for n, u in sorted(entry["open"].items())}}
                 for repo, entry in sorted(self.lists_new.items())[:LISTS_MOST]}
        text = json.dumps({"rows": rows, "lists": lists}, sort_keys=True, separators=(",", ":"))
        # The pull request reads beside, with their own digest.
        return {"rows": rows, "lists": lists, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "pulls": self.pulls.dump(),
                "checks": self.checks.dump()}

    @classmethod
    def load(cls, part) -> "Objects":
        """The tick before's issues and pull request reads, each part on its
        own: none of a part when anything of it is out of place."""
        found = cls._load(part)
        found.pulls = prshadow.Pulls.load(part.get("pulls") if isinstance(part, dict) else None)
        found.checks = checkshadow.Checks.load(part.get("checks") if isinstance(part, dict) else None)
        return found

    @classmethod
    def _load(cls, part) -> "Objects":
        """The tick before's issues, or none at all when anything of them is
        out of place (its digest, a row): then there is nothing to compare."""
        if not isinstance(part, dict) or not isinstance(part.get("rows"), list) or len(part["rows"]) > OBJECTS_MOST:
            return cls()
        rows, lists = part["rows"], part.get("lists")
        if not isinstance(lists, dict) or len(lists) > LISTS_MOST:
            return cls()
        text = json.dumps({"rows": rows, "lists": lists}, sort_keys=True, separators=(",", ":"))
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != part.get("sha256"):
            return cls()
        carried = {}
        for repo, entry in lists.items():
            if not (isinstance(repo, str) and _REPO.match(repo) and isinstance(entry, dict) and isinstance(entry.get("listed_at"), int)
                    and not isinstance(entry["listed_at"], bool) and entry["listed_at"] > 0 and isinstance(entry.get("open"), dict)
                    and all(isinstance(n, str) and n.isdigit() and isinstance(u, str) and _STAMP.match(u) for n, u in entry["open"].items())):
                return cls()
            carried[repo] = {"listed_at": entry["listed_at"], "open": {int(n): u for n, u in entry["open"].items()}}
        old = {}
        for row in rows:
            if not (isinstance(row, dict) and isinstance(row.get("repo"), str) and _REPO.match(row["repo"])
                    and isinstance(row.get("number"), int) and not isinstance(row["number"], bool) and row["number"] > 0
                    and isinstance(row.get("updated_at"), str) and _STAMP.match(row["updated_at"]) and isinstance(row.get("reads"), dict)
                    and all(isinstance(k, str) and _KEY.match(k) and isinstance(v, str) and _HEX.match(v) for k, v in row["reads"].items())
                    and all(isinstance(row.get(part, {}), dict)
                            and all(k in row["reads"] and isinstance(v, int) and not isinstance(v, bool) and v >= 0 for k, v in row.get(part, {}).items())
                            for part in ("counts", "given"))):
                return cls()
            old[(row["repo"], row["number"])] = {"updated_at": row["updated_at"], "reads": dict(row["reads"]), "counts": dict(row.get("counts", {})),
                                                 "given": dict(row.get("given", {}))}
        found = cls(old)
        found.lists_old = carried
        return found


def for_config(gh, objects: "Objects", cfg, how: str) -> "Incremental":
    """The planner's client wrapped as the Plan wraps it (scripts/plan.py): `how` the tick's mode, the kinds
    business.yml's `plan.incremental_skip` names always read from GitHub, and the control repository never
    answered from memory (`whole`: the ledgers its strict reads take whole)."""
    return Incremental(gh, objects, cfg.org, shadow=how in ("shadow", "on"), answer=how == "on", skip=skipped(cfg),
                       pulls=pulls_mode(cfg), checks=checks_mode(cfg), whole={cfg.control_repo})


class Incremental:
    """The planner's client, with each per-issue read shown to `objects`.
    Every read goes to the client it wraps, as without it."""

    def __init__(self, gh, objects: Objects, org: str, shadow: bool = False, clock=time.time, answer: bool = False, skip: set | None = None,
                 pulls: str | None = None, checks: str | None = None, whole: set | None = None):
        self._gh, self._objects, self._org = gh, objects, org
        # Repositories never answered from memory, in any mode or kind (`whole`): the control repository, whose
        # ledgers the strict reads take whole (runtime.ledger_comments, `strict`), since a comment edited there moves
        # no issue's updated_at, and an authorisation must never rest on the tick before's copy.
        self._whole = {str(name).lower() for name in (whole or ())}
        # In the shadow, each listed repository's since-list is read too (one
        # call each) and compared with its whole list.
        self._shadow, self._clock = shadow, clock
        # In `on`: per-issue reads answered from the tick before's answers
        # when nothing of the issue moved (Objects.from_memory), but the
        # kinds in `skip`.
        self._answer, self._skip = answer, set(skip or ())
        # The engine's pull request reads: judged by the bus in the shadow
        # (`pulls`: off, shadow or on; as the shadow when not said), and in
        # `on` answered from memory when the bus says nothing moved.
        pulls = pulls if pulls in MODES else ("shadow" if shadow else "off")
        objects.pulls.org, objects.pulls.compare, objects.pulls.mode = org, pulls in ("shadow", "on"), pulls
        # The check reads (P5f): judged in the shadow the same way (`checks`:
        # off, shadow or on), and in `on` a settled one answered from memory
        # when the bus has no check event of its commit since.
        checks = checks if checks in MODES else ("shadow" if shadow else "off")
        objects.checks.org, objects.checks.compare, objects.checks.mode = org, checks in ("shadow", "on"), checks
        self._pulls_answer, self._checks_answer = pulls == "on", checks == "on"
        # In `on` a per-issue read always asked of GitHub is not kept in the
        # lab: 22 December 2026 they were, one was over what the broker
        # relays, and no tick got any answer back.
        if answer:
            objects.unkept, objects.unkept_repos = frozenset(self._skip) | frozenset(ALWAYS_GITHUB), frozenset(self._whole)
        # The comment-level invalidation reads each repository's comments
        # written or edited since the tick before's list, once, when a
        # comments read first needs it (shadow and on); never the control
        # repository's, which is never answered from memory.
        if shadow or answer:
            objects.comment_reader = self._changed_comments
        objects.pulls.objects = objects
        objects.checks.objects = objects
        # The planner's batch of label events checks its answers against
        # what the tick before read (control#4334).
        if isinstance(gh, batchreads.Batched):
            gh.memory = objects

    def _changed_comments(self, repo: str, since: str):
        if str(repo).lower() in self._whole:
            return None
        return self._gh.repo_comments(self._org, repo, since)

    def _calls(self) -> int:
        def number(name):
            value = getattr(self._gh, name, 0)
            return value if isinstance(value, int) and not isinstance(value, bool) else 0
        return number("calls") + number("graphql_calls")

    def _pull_read(self, kind, owner, repo, number, branch, extra, ask):
        if self._pulls_answer and owner == self._org and kind not in self._skip and str(repo).lower() not in self._whole:
            try:
                remembered = self._objects.pulls.from_memory(kind, repo, int(number or 0), branch, extra, self._clock())
            except Exception:  # noqa: BLE001 - any doubt asks GitHub
                remembered = None
            if remembered is not None:
                return remembered
        before = self._calls()
        answer = ask()
        if owner == self._org:
            try:
                self._objects.pulls.observe(kind, repo, int(number or 0), branch, extra, answer, self._calls() - before, self._clock())
            except Exception:  # noqa: BLE001 - a measurement never changes a read
                pass
        return answer

    def pulls_for_branch(self, owner, repo, branch, state="all"):
        return self._pull_read("pulls_for_branch", owner, repo, 0, branch, state, lambda: self._gh.pulls_for_branch(owner, repo, branch, state=state))

    def pull(self, owner, repo, number):
        return self._pull_read("pull", owner, repo, number, "", None, lambda: self._gh.pull(owner, repo, number))

    def pull_files(self, owner, repo, number, max_pages=40):
        return self._pull_read("pull_files", owner, repo, number, "", max_pages, lambda: self._gh.pull_files(owner, repo, number, max_pages=max_pages))

    def pull_commits(self, owner, repo, number, max_pages=3):
        return self._pull_read("pull_commits", owner, repo, number, "", max_pages, lambda: self._gh.pull_commits(owner, repo, number, max_pages=max_pages))

    def _check_read(self, kind, owner, repo, ref, ask):
        if self._checks_answer and owner == self._org and kind not in self._skip and str(repo).lower() not in self._whole:
            try:
                remembered = self._objects.checks.from_memory(kind, repo, str(ref or ""), self._clock())
            except Exception:  # noqa: BLE001 - any doubt asks GitHub
                remembered = None
            if remembered is not None:
                return remembered
        before = self._calls()
        answer = ask()
        if owner == self._org:
            try:
                self._objects.checks.observe(kind, repo, str(ref or ""), answer, self._calls() - before, self._clock())
            except Exception:  # noqa: BLE001 - a measurement never changes a read
                pass
        return answer

    def fresh_issue(self, owner, repo, number):
        """The issue from GitHub now, whatever the mode: for a decision that acts on its text (planner
        `rescope_restart` relabels on it), never the tick before's answer. Shown to memory as any read is."""
        answer = self._gh.issue(owner, repo, number)
        if owner == self._org:
            try:
                self._objects.observe("issue", repo, number, (), {}, answer, now=self._clock())
            except Exception:  # noqa: BLE001 - a measurement never changes a read
                pass
        return answer

    def check_runs(self, owner, repo, sha):
        return self._check_read("check_runs", owner, repo, sha, lambda: self._gh.check_runs(owner, repo, sha))

    def statuses(self, owner, repo, sha):
        return self._check_read("statuses", owner, repo, sha, lambda: self._gh.statuses(owner, repo, sha))

    def runs_for_sha(self, owner, repo, sha):
        return self._check_read("runs_for_sha", owner, repo, sha, lambda: self._gh.runs_for_sha(owner, repo, sha))

    def __getattr__(self, name):
        attr = getattr(self._gh, name)
        if name not in KINDS or not callable(attr):
            return attr

        def read(owner, repo, number, *rest, **kwargs):
            if (self._answer and owner == self._org and name not in self._skip and name not in ALWAYS_GITHUB
                    and str(repo).lower() not in self._whole):
                try:
                    remembered = self._objects.from_memory(name, repo, number, rest, kwargs, self._clock())
                except Exception:  # noqa: BLE001 - any doubt asks GitHub
                    remembered = None
                if remembered is not None:
                    try:
                        self._objects.observe(name, repo, number, rest, kwargs, remembered, compare=False,
                                              given=self._objects.given(name, repo, number, rest, kwargs))
                    except Exception:  # noqa: BLE001
                        pass
                    return remembered
            answer = attr(owner, repo, number, *rest, **kwargs)
            if owner == self._org:
                try:
                    self._objects.observe(name, repo, number, rest, kwargs, answer, now=self._clock())
                except Exception:  # noqa: BLE001 - a measurement never changes a read
                    pass
            return answer
        return read

    def open_items(self, owner, repo):
        listed_at = self._clock()
        items = self._gh.open_items(owner, repo)
        if owner != self._org:
            return items
        try:
            self._objects.note_listed(repo, items)
            self._objects.note_list(repo, items, listed_at)
            since = self._objects.since_for(repo) if self._shadow else None
        except Exception:  # noqa: BLE001 - a measurement never changes a read
            since = None
        if since is not None:
            try:
                changed = self._gh.items_since(owner, repo, since)
            except Exception:  # noqa: BLE001 - the shadow's own read: not compared
                changed = None
            try:
                self._objects.compare_list(repo, changed)
            except Exception:  # noqa: BLE001
                pass
        return items
