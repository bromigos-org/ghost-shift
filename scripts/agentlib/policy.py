"""What the lead may start by itself: policy.yml, and the one function that
decides.

The lead (docs/lead.md) is a service the owner talks to. It holds no
credential and starts nothing. It hands a *start request* to the account
broker; the tick fetches the pending requests, and for each one `check`
says `start`, `propose` or `never`:

    start    file the ticket and put the start label on it
    propose  file the ticket without the start label: it waits for the owner
    never    file nothing

`check(request, cfg, policy, counters)` is deterministic and reads nothing
but its arguments: the request (already checked for its shape by
`parse_request`), business.yml, policy.yml, and what the planner knows that
neither file says (`Counters`): whether the LEAD_AUTOSTART switch is on, the
day, whether the repository is in scope and runs checks, and a few counts it
took from the Lead ledger. Everything that is not clearly allowed is
`propose`: an unknown kind, a limit, a path that is too wide, a policy that
has passed its review date. Nothing a request says can turn `propose` into
`start`.

A request can also follow an answer a person gave in the session store
(docs/lead.md, "Answers to requests"): its provenance is then
`request_answer_owner` or `request_answer_member`, and it carries the
store's signed resolution. This module reads that resolution's shape and
never the store: the planner, this module and start_check.py import
nothing of it (tests/test_sessions_boundary.py). An owner's answer may
start like the owner's own words, if policy.yml lists it; a member's answer
only ever proposes.

With `accounts.source: github-secrets` there is no broker and so no
request: nothing in this module is ever called, and policy.yml is inert.
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass
from datetime import date, datetime

from . import controlpaths, globs, miniyaml
from .config import NAME_RE, Config, repo_root

__all__ = ["Policy", "Triage", "Role", "Split", "SPLIT_DEFAULTS", "Groom", "GROOM_DEFAULTS", "Keep", "KEEP_DEFAULTS", "Unstick", "UNSTICK_DEFAULTS", "OwnerLane", "KEEP_KIND", "KEEP_PROVENANCE", "UNSTICK_KIND", "UNSTICK_PROVENANCE", "RESTART_KIND", "RESTART_PROVENANCE", "SIZE_KIND", "PLAN_KIND", "PLAN_PROVENANCE", "LAB_CONTENT_KIND", "SIZE_PROVENANCE", "WORDS_KIND", "WORDS_PROVENANCE", "QUESTION_KIND", "QUESTION_PROVENANCE", "QUESTION_DECISIONS", "QUESTION_BY_LEAD", "TRIAGE_KIND", "TRIAGE_PROVENANCE", "PolicyError", "RequestError", "Counters", "parse", "load", "parse_request", "check", "check_ticket", "capped", "ask_path", "ask_glob", "reserved_glob", "OUTCOMES", "TICKET_KIND",
           "MAX_TITLE", "MAX_BODY", "MAX_PATHS", "MAX_QUOTE", "path_ok", "PUBLIC_REPOS", "repo_public", "ANSWER_PROVENANCES", "PROPOSE_ONLY", "SCHEDULE_FILED", "SCHEDULE_DEFAULTS",
           "SCHEDULE_KIND", "DIRECTION", "DRAFT_PROVENANCES", "SCHEDULE_DRAFT", "SCHEDULE_MERGE", "SCHEDULE_PATH", "GOALS_KIND", "GOALS_PATH",
           "GOALS_DRAFT", "GOALS_MERGE", "DRAFT_RULES", "MERGE_RULES", "is_goals_request", "CHANNEL_PROPOSAL", "CHANNEL_PROPOSALS", "PROPOSERS"]

OUTCOMES = ("start", "propose", "never")
# A request to file an item in the company's tracker (docs/lead.md,
# "Tickets"): decided by `tracker_items`, never a start (`check_ticket`).
TICKET_KIND = "ticket"
# A structured proposal sent in a channel (docs/lead.md, "Messages in a
# channel"; the coordinator seat's `propose_ticket`): its fields as sent, a
# tracker item nothing starts from. Decided by `tracker_items.proposals`, not
# by `tracker_items.enabled` or its provenance list: a proposal is one by
# contract, whoever's word it is.
CHANNEL_PROPOSAL = "channel_proposal"
# The same, with who sent it as the session store signed it (never as its text says): an owner, or VECTOR's seat.
# What each is called in the Tracker ledger's source and in policy.yml's `triage.lead.wanted`.
CHANNEL_PROPOSALS = {CHANNEL_PROPOSAL: "", "channel_proposal_owner": "owner", "channel_proposal_carried": "carried",
                     "channel_proposal_seat": "seat"}
PROPOSERS = ("owner", "carried", "seat")
# Whom `triage.lead.wanted` may name. Never `carried`: an owner's own VECTOR carried it from a message they sent, but VECTOR also
# reads mail, notes and tickets, so whether it is wanted stays the lead's question (docs/lead.md, "Who proposed it").
MAY_BE_WANTED = ("owner", "seat")
# The lead's decision on a routine proposal (docs/lead.md, "Triage"): never a
# start, decided by `triage` in the planner, not by `check`.
TRIAGE_KIND = "triage"
TRIAGE_PROVENANCE = "lead_triage"
_TRIAGE_KEY = re.compile(r"^(?:(?:ghost|schedule)/[A-Za-z0-9._/-]{1,200}|plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
# The lead's reading of a ticket's size (docs/how-it-works.md, "The size
# check"; agentlib/sizecheck.py): never a start, decided by code in the
# planner from its answer, which is the body.
SIZE_KIND = "size"
# A big ticket's plan and definition of done, written by the lead's models
# for a ticket the size check found big (ticket 142; agentlib/sizeplan.py `plan_gate`).
PLAN_KIND = "plan"
PLAN_PROVENANCE = "lead_plan"
PLAN_DECISIONS = ("plan", "unknown")
_PLAN_KEY = re.compile(r"^plan/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9]{8}T[0-9]{6}Z$")
# The lead's "Done when" line for a tracker item (docs/lead.md, "Grooming the
# backlog"): which item (its key), the line as the body.
WORDS_KIND = "words"
WORDS_PROVENANCE = "lead_words"
# The lead's parts of a tracker item that names several repositories
# (docs/lead.md, "Grooming the backlog"): which item (its key, as `words`),
# the parts as JSON in the body; the tick checks each against the item
# (agentlib/splitparts.py) before any is filed.
PARTS_KIND = "parts"
PARTS_PROVENANCE = "lead_parts"
_WORDS_KEY = re.compile(r"^plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# The card keeper's reading of a card (docs/lead.md, "Keeping the cards
# true"; agentlib/keeper.py): which card and window (its key), the verdict,
# the line as the body, and the cited pull request or the lane it names.
KEEP_KIND = "keep"
KEEP_PROVENANCE = "lead_keep"
KEEP_VERDICTS = ("done", "agent", "owner", "not_yet")
# A reading that decided nothing: the two models differ, or one gave no answer that can be used. Written down (2026-12-22), nothing moves.
KEEP_READ = ("split", "unread")
# Which of the two first answers the deciding model took, when one of them was its own.
KEEP_SIDED = ("own", "other", "neither")
_KEEP_KEY = re.compile(r"^keep/(?:[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9})/[0-9]{8}T[0-9]{2}$")
_KEEP_EVIDENCE = re.compile(r"^(?:[A-Za-z0-9._-]{1,100}#[0-9]{1,9})?$")
# The lead's move on a stopped ticket (docs/lead.md, "Moving stopped work
# on"; agentlib/unstick.py): which ticket and window (its key), the move, and
# its words as the body (one JSON object the tick checks by code).
UNSTICK_KIND = "unstick"
UNSTICK_PROVENANCE = "lead_unstick"
UNSTICK_MOVES = ("rule", "narrow", "writer", "drop", "open", "done", "same", "changed", "look")
# A founder's "restart GS-n" to VECTOR: the tick starts
# that session's stuck ticket again, fresh, as an owner's "try again" on its
# card (planner `lead_restart`). The ticket as the store shows it, `org/repo#n`.
RESTART_KIND = "restart"
RESTART_PROVENANCE = "lead_restart"
_RESTART_KEY = re.compile(r"^restart/([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})/[0-9]{8}T[0-9]{2}$")
_RESTART_TICKET = re.compile(r"^([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)/([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})$")
_RESTART_SESSION = re.compile(r"^GS-[1-9][0-9]{0,15}$")
_UNSTICK_KEY = re.compile(r"^unstick/[A-Za-z0-9._-]{1,100}#[0-9]{1,9}/[0-9]{8}T[0-9]{2}$")
# A founder's answer to the lead's question about a tracker item that waits on
# a founder (docs/lead.md, "Questions for the founders"; agentlib/founderq.py):
# which item (its key), what the answer means, the comment as the body, the
# repository the item names, and the store's signed resolution.
QUESTION_KIND = "question"
QUESTION_PROVENANCE = "lead_question"
QUESTION_DECISIONS = ("go", "decline", "later", "other")
# The lead's question itself, open in the store: posted on the item as a comment.
QUESTION_ASKED = "asked"
# VECTOR's own decision on an item that waits on a founder but is not the founders' alone (docs/lead.md,
# "Who decides"; founderq.who_decides): `by: lead`, no signed answer; the tick checks by code that the
# item is one VECTOR decides before it acts.
QUESTION_BY_LEAD = "lead"
QUESTION_OPTION_KINDS = ("choose", "decline", "alternative", "owner_does_it")
_QUESTION_KEY = re.compile(r"^(?:plane|linear)/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SIZE_PROVENANCE = "lead_size"
SIZE_VERDICTS = ("whole", "split", "duplicate", "cannot", "big", "question", "not_needed", "unknown")
_SIZE_KEY = re.compile(r"^(?:size|narrow|large)/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9]{8}T[0-9]{6}Z$")
_ASSIGNEE = re.compile(r"^@?[A-Za-z0-9][A-Za-z0-9 ._·-]{0,63}$")
_KIND = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_PROVENANCE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_TIME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
_REPO_GLOB = re.compile(r"^[A-Za-z0-9._*?-]{1,100}$")
# A declared path: a repository glob (agentlib/globs.py) in plain characters
# only. It is written into the Lead ledger's block and into the issue's
# footer, so nothing in it may end a code span, a fence or a comment.
_PATH = re.compile(r"^[A-Za-z0-9._*?/+-]{1,200}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# The session store's resolution of an answer, as it signs it (docs/sessions.md,
# "Requests"). Written out here: this module imports nothing of the store.
_ANSWER_TIME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z$")
_ANSWER_REQUEST = re.compile(r"^req_[0-9a-hjkmnp-tv-z]{26}$")
_ANSWER_SESSION = re.compile(r"^ses_[0-9a-hjkmnp-tv-z]{26}$")
_ANSWER_SHORT = re.compile(r"^Q-[1-9][0-9]{0,8}$")
_ANSWER_OPTION = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_ANSWER_SUB = re.compile(r"^[!-~]{1,128}$")
_ANSWER_DEVICE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_ANSWER_WRITER = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_ANSWER_SIG = re.compile(r"^ed25519:[A-Za-z0-9+/]{86}==$")
_RESOLUTION_KEYS = frozenset({"v", "tenant", "request_id", "short_id", "version", "choice", "option_kind", "answered_by", "role", "via", "device",
                              "answered_at", "event"})
# The provenance of a start request that follows an answer, and the role of
# whoever answered. Only these carry a resolution, and only an answer that
# chose an option or an alternative is ever a start request.
ANSWER_PROVENANCES = {"request_answer_owner": "owner", "request_answer_member": "member"}
_ANSWER_KINDS = ("choose", "alternative")
_ANSWER_VIAS = ("phone", "watch", "desktop", "tui", "cli")
# Provenances that only ever propose: policy.yml may not list them in
# `start_alone.provenance`. A member's answer is not the owner's word.
PROPOSE_ONLY = ("request_answer_member",)
# The owner's words from the session store's direction bar, an owner-only
# route (docs/sessions.md, "Direction"): read like his private chat, but it
# starts work only where policy.yml lists it in `start_alone.provenance`.
DIRECTION = "owner_direction"
# A scheduled job VECTOR drafted (docs/lead.md, "Jobs: the schedule kind"):
# the owner's own words draft it (a pull request in the control repository),
# and only the owner's answer merges that exact file.
SCHEDULE_KIND = "schedule"
DRAFT_PROVENANCES = ("owner_verified", DIRECTION)
SCHEDULE_DRAFT, SCHEDULE_MERGE = "schedule.draft", "schedule.merge"
SCHEDULE_PATH = re.compile(r"^schedules/[a-z0-9][a-z0-9-]{0,48}\.md$")
# A change to the business's goals (docs/goals.md): kind `goal-change`, an
# ask kind, for the control repository's goals.md and nothing else. Drafted
# on the owner's words, merged only on his answer to the card, like a job.
GOALS_KIND = "goal-change"
GOALS_PATH = "goals.md"
GOALS_DRAFT, GOALS_MERGE = "goals.draft", "goals.merge"
DRAFT_RULES = (SCHEDULE_DRAFT, GOALS_DRAFT)
MERGE_RULES = (SCHEDULE_MERGE, GOALS_MERGE)
# A ticket a ghost filed (docs/tickets.md, "Tickets from the ghosts"): it
# starts by itself only where policy.yml lists this in
# `start_alone.provenance`, within `ghost_filed`'s guards. Its `follow-up`
# kind (something a change made necessary) may start when small; the lead's
# `follow-up` (an answer's follow-up, a reserved request) always asks.
GHOST_FILED = "ghost_filed"
GHOST_FOLLOW_UP = "follow-up"
# A ticket a scheduled job filed in the shared shape (docs/schedules.md,
# "Starting a schedule's tickets"): decided by the same intake as a ghost's,
# with its own caps (`schedule_filed`), and it starts by itself only where
# policy.yml lists this in `start_alone.provenance`.
SCHEDULE_FILED = "schedule_filed"
SYSTEM_FILED = (GHOST_FILED, SCHEDULE_FILED)
# An article a `writer: lab` job filed itself (decision 20261202-232216):
# the one kind the tick lets start beside `start_alone.kinds`, and only for
# such a job's checked run (planner `lab_content`), passed to `check` as
# `also_kinds`. Every other line of this file holds for it.
LAB_CONTENT_KIND = "content"
MIN_TITLE, MAX_TITLE = 8, 120
MAX_BODY = 8000
MAX_PATHS = 20
MAX_QUOTE = 500
MAX_SIZE = 100000

# A limit's value in words (docs/lead.md, "The limits on self-starts"). `none`: there is no such limit.
# `slots` (only `limits.open_at_once`): the work slots, business.yml
# `limits.max_parallel_work`, read each tick, times `limits.slots_share_pct`;
# so self-starts follow the room there is and no number of their own.
NONE_WORD, SLOTS_WORD = "none", "slots"
NO_LIMIT = 10 ** 9
# `merge_share:` (docs/lead.md, "The limits on self-starts"; agentlib/mergeshare.py):
# while too few starts end in a merge, self-starts get fewer slots. Absent: off.
MERGE_SHARE_RANGES = {"floor_pct": (1, 90), "days": (1, 14), "lag_hours": (0, 48), "min_starts": (1, 1000)}

DEFAULTS = {
    "start_alone": {"kinds": ["fix", "test", "docs", "chore", "ci-fix", "research"], "provenance": ["owner_verified", "request_answer_owner"],
                    "exclude_repos": [],
                    "max_changed_lines": 400, "need_checks": True, "public_repos": False},
    "limits": {"starts_per_day": 6, "open_at_once": 3, "per_repo_at_once": 1, "per_intake": 3, "proposals_per_day": 20, "slots_share_pct": 100},
    "always_ask": {"kinds": ["feature-large", "deps-major", "release", "migration", "delete", "ops", "goal-change", "message-out", "new-repo",
                             "follow-up"]},
    # `budget-change`, `outward-switch`: a business's budgets and switches for
    # acts are a person's change to the broker's configuration (docs/tools.md).
    "never": {"kinds": ["money", "secret", "sign-in", "live-arm", "other-company", "kill-switch", "policy-change", "budget-change", "outward-switch"]},
    # Items the lead may have the tick file in the company's tracker. Off
    # unless policy.yml switches it on; never a start, never the ready label.
    "tracker_items": {"enabled": False, "provenance": ["owner_verified"], "per_intake": 5, "per_day": 20, "proposals": True},
}
TRACKER_RANGES = {"per_intake": (0, 10), "per_day": (0, 40)}
# The runaway guards on tickets the ghosts file, in code: how deep a chain of
# ghost-filed tickets may start by itself, how many tickets one origin (the
# work a run was on) and all of them in 24 hours may file, how many may
# start by themselves in 24 hours (apart from the lead's starts), and up to
# what size a ghost's follow-up may start by itself.
GHOST_DEFAULTS = {"max_depth": 2, "per_origin": 3, "per_day": 10, "starts_per_day": 3, "follow_up_lines": 100}
GHOST_RANGES = {"max_depth": (1, 5), "per_origin": (0, 10), "per_day": (0, 50), "starts_per_day": (0, 20), "follow_up_lines": (1, MAX_SIZE)}
# The same guards for tickets the scheduled jobs file (per_origin: one run).
SCHEDULE_DEFAULTS = {"per_origin": 3, "per_day": 10, "starts_per_day": 3}
SCHEDULE_RANGES = {"per_origin": (0, 10), "per_day": (0, 50), "starts_per_day": (0, 20)}
# The order in which scheduled jobs and coding take the Claude accounts
# (docs/schedules.md, "Claude, in order"): an ordering rule, not a cap.
# Coding and review always take an account first. A `model: frontier`
# scheduled job takes Claude only on an account where one more run now
# leaves coding clear of a bench before that account's week resets: its share
# used, plus its pace over the last `pace_hours` until the reset, plus
# `run_cost_tenths` (tenths of a percent of a week: what one scheduled run
# uses), stays at or under `ceiling_pct`. Otherwise the job runs at once on
# the gateway's model, and on the lab's if that cannot answer.
# run_cost_tenths 20: 2% of a week a run, measured 2026-11-30 (provisional until the model trial).
# `max_age_hours`: a reading older than this is unknown, and an unknown
# account has no room (the fleet's ledger does not see use from outside it).
# `five_hour_ceiling_pct` and `five_hour_cost_tenths`: the same for the
# five-hour window, which coding fills.
SCHEDULE_CLAUDE_DEFAULTS = {"ceiling_pct": 90, "run_cost_tenths": 20, "pace_hours": 24, "max_age_hours": 6, "five_hour_ceiling_pct": 90,
                            "five_hour_cost_tenths": 50}
SCHEDULE_CLAUDE_RANGES = {"ceiling_pct": (10, 100), "run_cost_tenths": (0, 200), "pace_hours": (1, 168), "max_age_hours": (1, 168),
                          "five_hour_ceiling_pct": (10, 100), "five_hour_cost_tenths": (0, 500)}
# The order of our own load on the lab (docs/schedules.md, "Our own load
# first in line"): scheduled runs that call the lab's model, and model
# trials, start one after another, at most `local_at_once` at a time; and
# scheduled runs of any model hold at most `at_once` lane pods, so the
# ghosts' work and the tick always find one. Ordering, not a cap on the
# model: a run past the number waits for a later tick, within its window.
# `starts_per_tick`: runs that share a start minute are spread over ticks.
# `fair` (0 or 1, off by default): the due jobs go in the order they fell due,
# longest-waiting first, not the list's (by name), and a run on the lab's model
# counts only against `local_at_once` and the pods, not `starts_per_tick`. Measured
# 2026-12-14 to 17: a due run started 34 minutes late on average, 483 at worst,
# and the latest names waited longest (ux-walk 442 on average, stale-triage 219).
SCHEDULE_ORDER_DEFAULTS = {"local_at_once": 2, "at_once": 3, "starts_per_tick": 2, "fair": 0}
SCHEDULE_ORDER_RANGES = {"local_at_once": (1, 10), "at_once": (1, 20), "starts_per_tick": (1, 20), "fair": (0, 1)}
# `model_comparison:` (docs/schedules.md, "The model comparison"; agentlib/
# comparison.py): the tick starts the scheduled jobs' model trials itself,
# one at a time, only when the lab is idle and only on the paid models whose
# plans have room. Off unless a business switches it on. `every_days`: how
# often each job is compared again; `timeout_minutes`: a trial's wall clock
# (its arms and both judges run one after another).
MODEL_COMPARISON_DEFAULTS = {"enabled": False, "every_days": 14, "timeout_minutes": 120}
MODEL_COMPARISON_RANGES = {"every_days": (1, 90), "timeout_minutes": (30, 300)}
# The size check (docs/how-it-works.md, "The size check"; agentlib/
# sizecheck.py): off unless a business switches it on. How many splits and
# narrowings a tick and a day may decide, into how many parts, how many
# splits deep before a person sees it, how long a first start waits for the
# check, and how many of the parts may start by themselves in a day (apart
# from the ghosts' own tickets).
SPLIT_DEFAULTS = {"enabled": False, "per_tick": 2, "per_day": 6, "max_children": 4, "max_depth": 2, "wait_minutes": 30, "starts_per_day": 4}
# `groom:` (docs/lead.md, "Grooming the backlog"): the lead's standing job on
# the tracker's backlog. Off unless a business switches it on.
GROOM_DEFAULTS = {"enabled": False, "per_tick": 2, "per_day": 8, "stale_days": 7, "close_done": True, "public": False, "public_mode": "propose", "general_mode": "propose",
                  "public_per_day": 4, "system_per_day": 0, "fill": False, "free_idle": False}
GROOM_RANGES = {"per_tick": (0, 30), "per_day": (0, 500), "stale_days": (1, 60), "public_per_day": (0, 500), "system_per_day": (0, 50)}
GROOM_PUBLIC_MODES = ("propose", "start")
# `watchdog:` (docs/lead.md, "The owner's asks that nobody started"): an
# owner's ask in the backlog, not started, older than `owner_ask_hours` is
# said in the tick report, noted on the item once a day, and promoted past
# grooming's caps (at most `owner_ask_per_tick` a tick) when a ghost can do
# it, else put on the coordinator's lane. On by default: an owner's ask that
# nobody starts is never silent.
WATCHDOG_DEFAULTS = {"owner_ask_hours": 24, "owner_ask_per_tick": 2}
WATCHDOG_RANGES = {"owner_ask_hours": (1, 168), "owner_ask_per_tick": (0, 10)}
# `keep:` (docs/lead.md, "Keeping the cards true"): the card keeper. Off
# unless a business switches it on. `every_hours`: how often each of the
# owner's cards is read again; `per_tick` and `per_day`: the cards a reading
# may resolve, hand on, rewrite or park (the facts the tick reads with no
# model have their own cap, FACTS_PER_TICK in the planner); `stale_days`: a
# card untouched this long is read first.
KEEP_DEFAULTS = {"enabled": False, "every_hours": 6, "per_tick": 4, "per_day": 20, "stale_days": 7}
KEEP_RANGES = {"every_hours": (1, 24), "per_tick": (0, 10), "per_day": (0, 100), "stale_days": (2, 60)}
# `unstick:` (docs/lead.md, "Moving stopped work on"): the lead's moves on
# stopped tickets. `every_hours`: how often a stopped ticket is offered to the
# lead again; `per_tick` and `per_day`: the moves carried out. Off unless a
# business switches it on.
# `stall`, `stall_hours`, `stall_tries`: work that stalls (agentlib/stall.py): a ghost's pull
# request or worked ticket with no progress this long gets its next step by its shape, and after this many
# tries of the same step on the same head, the coordinator's lane.
# `old_leftovers`: the tickets whose leftovers, filed as tickets of their own until 22 December 2026, the lead reads
# (docs/lead.md, "What is left over stays on the ticket"): each as `<repo>#<n>`, or `all`; none unless named.
UNSTICK_DEFAULTS = {"old_leftovers": [], "enabled": False, "every_hours": 2, "per_tick": 4, "per_day": 30, "age_hours": 6, "ladder": True, "pick_after_hours": 2,
                    "stall": True, "stall_hours": 2, "stall_tries": 3, "look": False}
UNSTICK_RANGES = {"every_hours": (1, 24), "per_tick": (0, 40), "per_day": (0, 300), "age_hours": (1, 72), "pick_after_hours": (1, 72),
                  "stall_hours": (1, 72), "stall_tries": (1, 10)}
# `owner_lane:` (docs/lead.md, "The owner's lane"; agentlib/ownerlane.py):
# only reserved reasons reach the owner. Off unless a business switches it on.
# `logins`: the accounts only the owner holds (an act that needs one of them
# is his); `retry_failed_runs`: a scheduled job's failed run is run again once.
OWNER_LANE_KEYS = ("enabled", "logins", "retry_failed_runs")
SPLIT_RANGES = {"per_tick": (0, 10), "per_day": (0, 50), "max_children": (2, 4), "max_depth": (1, 3), "wait_minutes": (5, 240), "starts_per_day": (0, 20)}
LIMIT_RANGES = {"starts_per_day": (0, 100), "open_at_once": (0, 50), "per_repo_at_once": (0, 20), "per_intake": (0, 20), "proposals_per_day": (0, 200), "slots_share_pct": (1, 100)}
# What a request for a public repository gets (`lead.public_repos`). Only
# `never` for now: the ticket the tick files carries the lead's brief and the
# owner's own words, and his private chat does not belong in an issue anyone
# can read. A later setting could file such a ticket without the quote and
# the brief; until one exists, nothing else is accepted.
PUBLIC_REPOS = ("never",)


class PolicyError(ValueError):
    """policy.yml cannot be used. Until it can, every request is proposed."""


class RequestError(ValueError):
    """A start request that is not one. It is dropped."""


@dataclass(frozen=True)
class Policy:
    enabled: bool
    owner: str
    review_by: date | None      # None: no such date
    public_repos: str
    start_kinds: tuple
    provenance: tuple
    exclude_repos: tuple
    max_changed_lines: int
    need_checks: bool
    # `start_alone.public_repos` (docs/lead.md, "Public repositories"): a
    # ticket our own system filed (`ghost_filed`, `schedule_filed`) of a
    # `start_alone` kind may start in a public repository. Never the lead's
    # tickets (`lead.public_repos`).
    public_starts: bool
    starts_per_day: int
    open_at_once: int
    per_repo_at_once: int
    per_intake: int
    proposals_per_day: int
    slots_share_pct: int
    ask_kinds: tuple
    never_kinds: tuple
    # `tracker_items` (docs/lead.md, "Tickets").
    tracker_enabled: bool = False
    tracker_provenance: tuple = ("owner_verified",)
    tracker_per_intake: int = 5
    tracker_per_day: int = 20
    tracker_proposals: bool = True     # `tracker_items.proposals`: a channel's structured proposals are filed
    # `ghost_filed` (docs/tickets.md, "Tickets from the ghosts"), as sorted pairs.
    ghost: tuple = tuple(sorted(GHOST_DEFAULTS.items()))
    # `kind_scopes` (docs/lead.md, "policy.yml"): a kind that starts by
    # itself only in these repositories and only for these paths, as
    # sorted (kind, repos, paths) triples.
    kind_scopes: tuple = ()
    # `schedule_filed` (docs/schedules.md), as sorted pairs.
    schedule: tuple = tuple(sorted(SCHEDULE_DEFAULTS.items()))
    # `triage` (docs/lead.md, "Triage"; agentlib/triage.py): who decides what
    # doesn't start by itself. None: no block, today's behaviour.
    triage: "Triage | None" = None
    # `split` (docs/how-it-works.md, "The size check"): None when it is off.
    split: "Split | None" = None
    # `groom` (docs/lead.md, "Grooming the backlog"): None when it is off.
    groom: "Groom | None" = None
    # `watchdog` (docs/lead.md, "The owner's asks that nobody started").
    owner_ask_hours: int = WATCHDOG_DEFAULTS["owner_ask_hours"]
    owner_ask_per_tick: int = WATCHDOG_DEFAULTS["owner_ask_per_tick"]
    # `learning` (docs/lead.md, "Learning the owner's answers"): the lead
    # predicts the owner's answers in a dry run and may be offered a kind of
    # card once it matched at least `agreement_percent` of his most recent
    # `min_answers` answers. None: no block, nothing learned (another
    # business's copy keeps today's behaviour until it opts in).
    learning: "Learning | None" = None
    # `schedule_claude` (docs/schedules.md, "Claude, in order"), as sorted pairs.
    schedule_claude: tuple = tuple(sorted(SCHEDULE_CLAUDE_DEFAULTS.items()))
    # `schedule_order` (docs/schedules.md, "Our own load first in line"), as sorted pairs.
    schedule_order: tuple = tuple(sorted(SCHEDULE_ORDER_DEFAULTS.items()))
    # `model_comparison` (docs/schedules.md, "The model comparison"), as sorted
    # pairs of its numbers; None when it is off.
    model_comparison: "tuple | None" = None
    # `keep` (docs/lead.md, "Keeping the cards true"): None when it is off.
    keep: "Keep | None" = None
    # `unstick` (docs/lead.md, "Moving stopped work on"): None when it is off.
    unstick: "Unstick | None" = None
    # `owner_lane` (docs/lead.md, "The owner's lane"): None when it is off.
    owner_lane: "OwnerLane | None" = None
    # `limits.open_at_once: slots`: `open_at_once` is then only the number for a caller that counts no slots.
    open_follows_slots: bool = False
    # `merge_share`, as sorted pairs; None when it is off.
    merge_share: "tuple | None" = None

    def expired(self, today: date | None) -> bool:
        """Past `lead.review_by`, for a business that sets one. A day that is not known counts as past."""
        return today is None or (self.review_by is not None and today > self.review_by)

    def ghost_limit(self, key: str) -> int:
        """A `ghost_filed` setting (GHOST_DEFAULTS)."""
        return dict(self.ghost)[key]

    def schedule_limit(self, key: str) -> int:
        """A `schedule_filed` setting (SCHEDULE_DEFAULTS)."""
        return dict(self.schedule)[key]

    def claude_order(self, key: str) -> int:
        """A `schedule_claude` setting (SCHEDULE_CLAUDE_DEFAULTS)."""
        return dict(self.schedule_claude)[key]


@dataclass(frozen=True)
class Role:
    """A person's lane in `triage.roles` (the coordinator's): the kinds,
    paths and repositories whose proposals are theirs to decide."""
    kinds: tuple = ()
    paths: tuple = ()
    repos: tuple = ()


@dataclass(frozen=True)
class Triage:
    """policy.yml `triage:` (agentlib/triage.py). `owner_kinds` and
    `owner_paths` are the owner's besides `always_ask` and `never`, which
    are always his; `coordinator` the coordinator's lane, or None; the lead
    decides the rest only while `lead_enabled`, at most `lead_per_day` a day
    (NO_LIMIT: the business wrote `none`; a file that says nothing keeps 30,
    since each decision is that company's model use)."""
    owner_kinds: tuple = ()
    owner_paths: tuple = ()
    coordinator: Role | None = None
    lead_enabled: bool = False
    lead_per_day: int = 30
    # Whose channel proposals the company already wants (MAY_BE_WANTED): the lead checks only that one is not done, not a copy and clear.
    wanted: tuple = ("owner",)
    # The groups of look-alike tickets the lead reads (agentlib/leadproof.py `offer_alike`), each named by one of its tickets, or `all`.
    alike: tuple = ()


@dataclass(frozen=True)
class Split:
    """policy.yml `split:` while it is on (SPLIT_DEFAULTS, SPLIT_RANGES)."""
    per_tick: int = SPLIT_DEFAULTS["per_tick"]
    per_day: int = SPLIT_DEFAULTS["per_day"]
    max_children: int = SPLIT_DEFAULTS["max_children"]
    max_depth: int = SPLIT_DEFAULTS["max_depth"]
    wait_minutes: int = SPLIT_DEFAULTS["wait_minutes"]
    starts_per_day: int = SPLIT_DEFAULTS["starts_per_day"]


@dataclass(frozen=True)
class Groom:
    """policy.yml `groom:` while it is on (GROOM_DEFAULTS, GROOM_RANGES):
    decision-ready backlog items promoted, at most `per_tick` a tick and
    `per_day` in 24 hours (the tracker's `open_at_once` and `per_tick` hold
    too); an item in progress with no session, no pull request and no
    change for `stale_days` asked about once, then returned to the queue;
    with `close_done`, an open item a merged pull request says it finishes
    is closed with that evidence. With `public` (and
    `start_alone.public_repos`), an item for a public repository is promoted
    too, its issue written without anything private (docs/lead.md,
    "Grooming the backlog")."""
    per_tick: int = GROOM_DEFAULTS["per_tick"]
    per_day: int = GROOM_DEFAULTS["per_day"]
    stale_days: int = GROOM_DEFAULTS["stale_days"]
    close_done: bool = GROOM_DEFAULTS["close_done"]
    public: bool = GROOM_DEFAULTS["public"]
    # `propose`: a public item's drafted issue goes to the coordinator's
    # lane, with its exact text, instead of being filed; `start`: filed.
    public_mode: str = GROOM_DEFAULTS["public_mode"]
    # The same for a ticket the lead wrote in general words, because the run that filed the item had read the lab or the
    # company's records (docs/security.md, "What may reach a public repository"): `propose` until ten drafts were read clean.
    general_mode: str = GROOM_DEFAULTS["general_mode"]
    public_per_day: int = GROOM_DEFAULTS["public_per_day"]
    # The system's own proposals the lead accepted, promoted like any item
    # (2026-12-02), at most this many a day (0: never).
    # Retired 2026-12-09 (the owner: never cap our own systems): still read,
    # so an older policy.yml loads, and decides nothing.
    system_per_day: int = GROOM_DEFAULTS["system_per_day"]
    # The lead fills free writers by itself (2026-12-09: 0 of 1,244 items
    # promoted for 15 hours while writers stood free and 528 of the system's
    # own proposals waited for an accept): while fewer tickets can start than
    # there are free work slots, the system's own proposals are promoted with
    # no accept line, at most the gap a tick, best first, under every check;
    # never a founder's matter or the engine's own guards.
    fill: bool = GROOM_DEFAULTS["fill"]
    # The ghost taken off an item it no longer works on (agentlib/idleghost.py).
    # Off: such items are counted and reported, and nothing is written.
    # A moment (with its time zone) turns it on from then: what the lead
    # decided before it on an item whose last try was stopped or filed again
    # was decided without being told so, and does not count.
    free_idle: bool | datetime = GROOM_DEFAULTS["free_idle"]


@dataclass(frozen=True)
class Learning:
    """policy.yml `learning:`. Both numbers have floors the session store
    holds too (10 answers, 80 percent)."""
    enabled: bool = False
    min_answers: int = 30
    agreement_percent: int = 95


LEARNING_RANGES = {"min_answers": (10, 500), "agreement_percent": (80, 100)}


@dataclass(frozen=True)
class Keep:
    """policy.yml `keep:` while it is on (KEEP_DEFAULTS, KEEP_RANGES): each
    of the owner's Needs-you and Proposed cards read again every
    `every_hours` by the lead's two readings; at most `per_tick` verdicts
    carried out a tick and `per_day` in 24 hours; a card untouched for
    `stale_days` read first (docs/lead.md, "Keeping the cards true")."""
    every_hours: int = KEEP_DEFAULTS["every_hours"]
    per_tick: int = KEEP_DEFAULTS["per_tick"]
    per_day: int = KEEP_DEFAULTS["per_day"]
    stale_days: int = KEEP_DEFAULTS["stale_days"]


@dataclass(frozen=True)
class Unstick:
    """policy.yml `unstick:` while it is on (UNSTICK_DEFAULTS, UNSTICK_RANGES):
    each stopped ticket the lead may move offered to it every `every_hours`;
    at most `per_tick` moves carried out a tick and `per_day` in 24 hours."""
    every_hours: int = UNSTICK_DEFAULTS["every_hours"]
    per_tick: int = UNSTICK_DEFAULTS["per_tick"]
    per_day: int = UNSTICK_DEFAULTS["per_day"]
    # A stopped ticket with no mover, or one waiting on words no one in the
    # system owns, unchanged this long, goes to the lead (docs/lead.md).
    age_hours: int = UNSTICK_DEFAULTS["age_hours"]
    # The hand-off ladder (agentlib/ladder.py; decision 20261202-210000): a stop climbs to the same writer
    # once more, another model family, VECTOR, then a builder, instead of resting under the stuck label.
    ladder: bool = UNSTICK_DEFAULTS["ladder"]
    # A ghost's question with its own pick and reason that VECTOR has not decided goes ahead on that pick after
    # this long (lead/answering.py `ghosts_pick`), marked; never a founders' matter.
    pick_after_hours: int = UNSTICK_DEFAULTS["pick_after_hours"]
    # Work that stalls (agentlib/stall.py): no progress for `stall_hours` and its next step is
    # queued by its shape; after `stall_tries` tries of the same step on the same head, the coordinator's lane.
    stall: bool = UNSTICK_DEFAULTS["stall"]
    stall_hours: int = UNSTICK_DEFAULTS["stall_hours"]
    stall_tries: int = UNSTICK_DEFAULTS["stall_tries"]
    old_leftovers: tuple = ()
    # A stopped ticket may be started again to read the lab's own log (docs/lab-reads.md; unstick.py `look`):
    # on only where the broker answers a run's lab reads.
    look: bool = UNSTICK_DEFAULTS["look"]


@dataclass(frozen=True)
class OwnerLane:
    """policy.yml `owner_lane:` while it is on: an item reaches the owner only
    for a reserved reason (money, a secret or sign-in only his account can
    give, legal terms, arming or the kill switch, sending in his name, or an
    act that needs one of `logins`), everything else goes to the lead or the
    coordinator; a failed scheduled run is run again once
    (`retry_failed_runs`) and is never his."""
    logins: tuple = ()
    retry_failed_runs: bool = True


@dataclass(frozen=True)
class Counters:
    """What the planner knows for one request that neither file says: the
    switch, the day, the repository as it is now, and what it counted in
    the Lead ledger. Every default is the one that does not start."""
    autostart: bool = False            # the repository variable LEAD_AUTOSTART is exactly `true`
    today: date | None = None          # the day in UTC (past `lead.review_by`: propose)
    repo_in_scope: bool = False        # a repository agents work on at all (business.yml)
    repo_has_checks: bool = False      # its default branch's tip has checks
    repo_private: bool = False         # GitHub says the repository is private (not known: public)
    starts_today: int = 0              # tickets the lead started in the last 24 hours
    open: int = 0                      # of the tickets it started, how many are still open
    open_in_repo: int = 0              # ... in this request's repository
    open_limit: int | None = None      # how many may be open now (planner `self_start_limit`: the work slots, less under the merge-share guard)
    from_intake: int = 0               # tickets already filed from the same message
    proposals_today: int = 0           # tickets the lead filed as proposals in the last 24 hours
    tracker_configured: bool = False   # business.yml names a tracker (tickets.plane or tickets.linear)
    items_from_intake: int = 0         # tracker items already filed from the same message
    items_today: int = 0               # tracker items the lead had filed in the last 24 hours
    # An alert's `fix` ticket the event bus filed from fixed words, whose alert fires now (planner
    # `alarm_start`): it names no files (it cannot know them), and the owner's rule is that alerts are
    # the agents' own events and start work without asking, so `no-paths` does not hold it. Every
    # other line does, and its pull request still goes through review and the protected paths.
    alarm: bool = False


# ------------------------------------------------------------- policy.yml

def _only(data: dict, known, where: str) -> None:
    extra = sorted(set(data) - set(known))
    if extra:
        raise PolicyError(f"unknown key(s) in {where}: {', '.join(extra)}")


def _section(data: dict, name: str) -> dict:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise PolicyError(f"`{name}` must be a mapping")
    return value


def _words(value, regex, what: str, least: int = 0) -> tuple:
    if not isinstance(value, list) or len(value) < least or not all(isinstance(item, str) and regex.match(item) for item in value) or len(set(value)) != len(value):
        raise PolicyError(f"{what} must be a list of different short words")
    return tuple(value)


def _number(value, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PolicyError(f"{what} must be a whole number from {low} to {high}")
    return value


def said(limit: int) -> str:
    """A limit in a sentence: its number, or "no limit"."""
    return "no limit" if limit >= NO_LIMIT else str(limit)


def _limit(value, low: int, high: int, what: str) -> int:
    """A limit's number, or NO_LIMIT for the word `none`."""
    return NO_LIMIT if value == NONE_WORD else _number(value, low, high, f"{what} must be `{NONE_WORD}`, or it")


def _flag(value, what: str) -> bool:
    if not isinstance(value, bool):
        raise PolicyError(f"{what} must be true or false")
    return value


def _from(value, what: str) -> bool | datetime:
    """true, false, or the moment from which it is true."""
    if isinstance(value, bool):
        return value
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        moment = None
    if moment is not None and moment.tzinfo is not None:
        return moment
    raise PolicyError(f"{what} must be true, false or a moment with its time zone (2026-12-26T14:00:00-08:00)")


def parse(text: str) -> Policy:
    """policy.yml, strict: an unknown key, a kind in two lists or a value of
    the wrong kind is an error. Everything but `lead.owner` and
    `lead.review_by` has a default."""
    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as error:
        raise PolicyError(f"policy.yml: {error}") from error
    _only(data, ("lead", "start_alone", "limits", "always_ask", "never", "tracker_items", "ghost_filed", "schedule_filed", "kind_scopes", "triage",
                 "split", "groom", "learning", "schedule_claude", "schedule_order", "model_comparison", "keep", "unstick", "owner_lane", "watchdog",
                 "merge_share"), "policy.yml")
    scopes = []
    for kind, scope in sorted(_section(data, "kind_scopes").items()):
        where = f"`kind_scopes.{kind}`"
        if not isinstance(kind, str) or not _KIND.match(kind) or not isinstance(scope, dict):
            raise PolicyError(f"{where} must be a kind with `repos` and `paths`")
        _only(scope, ("repos", "paths"), where[1:-1])
        repos = _words(scope.get("repos"), _REPO_GLOB, f"{where}.repos", least=1)
        paths = scope.get("paths")
        if not isinstance(paths, list) or not paths or len(paths) > MAX_PATHS or not all(isinstance(p, str) and path_ok(p) for p in paths):
            raise PolicyError(f"{where}.paths must be a list of up to {MAX_PATHS} path patterns")
        scopes.append((kind, repos, tuple(paths)))
    ghost = _section(data, "ghost_filed")
    _only(ghost, GHOST_DEFAULTS, "ghost_filed")
    watch = _section(data, "watchdog")
    _only(watch, WATCHDOG_DEFAULTS, "watchdog")
    scheduled = _section(data, "schedule_filed")
    _only(scheduled, SCHEDULE_DEFAULTS, "schedule_filed")
    claude_order = _section(data, "schedule_claude")
    _only(claude_order, SCHEDULE_CLAUDE_DEFAULTS, "schedule_claude")
    load_order = _section(data, "schedule_order")
    _only(load_order, SCHEDULE_ORDER_DEFAULTS, "schedule_order")
    lead, alone, limits, ask, never, items = (_section(data, name) for name in ("lead", "start_alone", "limits", "always_ask", "never", "tracker_items"))
    _only(items, DEFAULTS["tracker_items"], "tracker_items")
    _only(lead, ("enabled", "owner", "review_by", "public_repos"), "lead")
    _only(alone, DEFAULTS["start_alone"], "start_alone")
    _only(limits, DEFAULTS["limits"], "limits")
    _only(ask, ("kinds",), "always_ask")
    _only(never, ("kinds",), "never")
    owner = lead.get("owner")
    if not isinstance(owner, str) or not _LOGIN.match(owner):
        raise PolicyError("`lead.owner` must be a GitHub login")
    try:
        review_by = None if lead.get("review_by") == NONE_WORD else \
            datetime.strptime(lead.get("review_by") if isinstance(lead.get("review_by"), str) else "", "%Y-%m-%d").date()
    except ValueError:
        raise PolicyError('`lead.review_by` must be a date, written as "YYYY-MM-DD" in quotes, or `none`') from None
    share = _section(data, "merge_share")
    if "merge_share" in data:
        _only(share, MERGE_SHARE_RANGES, "merge_share")
        if set(share) != set(MERGE_SHARE_RANGES):
            raise PolicyError(f"`merge_share` needs all of: {', '.join(MERGE_SHARE_RANGES)}")
    public_repos = lead.get("public_repos", "never")
    if public_repos not in PUBLIC_REPOS:
        raise PolicyError(f"`lead.public_repos` must be one of: {', '.join(PUBLIC_REPOS)}")

    def setting(section: dict, name: str, key: str):
        return section.get(key, DEFAULTS[name][key])

    start_kinds = _words(setting(alone, "start_alone", "kinds"), _KIND, "`start_alone.kinds`")
    ask_kinds = _words(setting(ask, "always_ask", "kinds"), _KIND, "`always_ask.kinds`")
    never_kinds = _words(setting(never, "never", "kinds"), _KIND, "`never.kinds`")
    twice = sorted((set(start_kinds) & set(ask_kinds)) | (set(start_kinds) & set(never_kinds)) | (set(ask_kinds) & set(never_kinds)))
    if twice:
        raise PolicyError(f"a kind may be in one list only: {', '.join(twice)}")
    if TICKET_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{TICKET_KIND}` is decided by `tracker_items`, not listed as a kind")
    if TRIAGE_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{TRIAGE_KIND}` is the lead's decision on a proposal (`triage`), not listed as a kind")
    if UNSTICK_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{UNSTICK_KIND}` is the lead's move on a stopped ticket, not listed as a kind")
    if RESTART_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{RESTART_KIND}` is a founder's restart of a stuck ticket, not listed as a kind")
    if KEEP_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{KEEP_KIND}` is the card keeper's reading of a card, not listed as a kind")
    if WORDS_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{WORDS_KIND}` is the lead's words for a tracker item, not listed as a kind")
    if PARTS_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{PARTS_KIND}` is the lead's parts of a tracker item, not listed as a kind")
    if SIZE_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{SIZE_KIND}` is the size check's reading of a ticket (`split`), not listed as a kind")
    if PLAN_KIND in set(start_kinds) | set(ask_kinds) | set(never_kinds):
        raise PolicyError(f"`{PLAN_KIND}` is the lead's plan of a big ticket (`split`), not listed as a kind")
    follows = setting(limits, "limits", "open_at_once") == SLOTS_WORD
    provenance = _words(setting(alone, "start_alone", "provenance"), _PROVENANCE, "`start_alone.provenance`")
    proposing = sorted(set(provenance) & set(PROPOSE_ONLY))
    if proposing:
        raise PolicyError(f"`start_alone.provenance` may not list {', '.join(proposing)}: it only ever proposes")
    return Policy(
        enabled=_flag(lead.get("enabled", True), "`lead.enabled`"),
        owner=owner,
        review_by=review_by,
        public_repos=public_repos,
        start_kinds=start_kinds,
        provenance=provenance,
        exclude_repos=_words(setting(alone, "start_alone", "exclude_repos"), _REPO_GLOB, "`start_alone.exclude_repos`"),
        max_changed_lines=_number(setting(alone, "start_alone", "max_changed_lines"), 1, MAX_SIZE, "`start_alone.max_changed_lines`"),
        need_checks=_flag(setting(alone, "start_alone", "need_checks"), "`start_alone.need_checks`"),
        public_starts=_flag(setting(alone, "start_alone", "public_repos"), "`start_alone.public_repos`"),
        ask_kinds=ask_kinds,
        never_kinds=never_kinds,
        tracker_enabled=_flag(setting(items, "tracker_items", "enabled"), "`tracker_items.enabled`"),
        tracker_provenance=_words(setting(items, "tracker_items", "provenance"), _PROVENANCE, "`tracker_items.provenance`"),
        tracker_per_intake=_limit(setting(items, "tracker_items", "per_intake"), *TRACKER_RANGES["per_intake"], "`tracker_items.per_intake`"),
        tracker_per_day=_limit(setting(items, "tracker_items", "per_day"), *TRACKER_RANGES["per_day"], "`tracker_items.per_day`"),
        tracker_proposals=_flag(setting(items, "tracker_items", "proposals"), "`tracker_items.proposals`"),
        **{key: (_number if key == "slots_share_pct" else _limit)(NONE_WORD if follows and key == "open_at_once" else setting(limits, "limits", key),
                                                                  *LIMIT_RANGES[key], f"`limits.{key}`") for key in LIMIT_RANGES},
        open_follows_slots=follows,
        merge_share=tuple(sorted((key, _number(share[key], *MERGE_SHARE_RANGES[key], f"`merge_share.{key}`")) for key in MERGE_SHARE_RANGES))
        if "merge_share" in data else None,
        # `max_depth` is a number always: without it a chain that files its own next ticket has no reader.
        ghost=tuple(sorted((key, (_number if key == "max_depth" else _limit)(ghost.get(key, default), *GHOST_RANGES[key], f"`ghost_filed.{key}`")) for key, default in GHOST_DEFAULTS.items())),
        kind_scopes=tuple(scopes),
        schedule=tuple(sorted((key, _limit(scheduled.get(key, default), *SCHEDULE_RANGES[key], f"`schedule_filed.{key}`"))
                              for key, default in SCHEDULE_DEFAULTS.items())),
        triage=_triage(data["triage"], ask_kinds, never_kinds, start_kinds) if "triage" in data else None,
        split=_split(_section(data, "split")),
        groom=_groom(_section(data, "groom")),
        **{key: _number(watch.get(key, WATCHDOG_DEFAULTS[key]), *WATCHDOG_RANGES[key], f"`watchdog.{key}`") for key in WATCHDOG_RANGES},
        learning=_learning(data["learning"]) if "learning" in data else None,
        schedule_claude=tuple(sorted((key, _number(claude_order.get(key, default), *SCHEDULE_CLAUDE_RANGES[key], f"`schedule_claude.{key}`"))
                                     for key, default in SCHEDULE_CLAUDE_DEFAULTS.items())),
        schedule_order=tuple(sorted((key, _number(load_order.get(key, default), *SCHEDULE_ORDER_RANGES[key], f"`schedule_order.{key}`"))
                                    for key, default in SCHEDULE_ORDER_DEFAULTS.items())),
        model_comparison=_model_comparison(_section(data, "model_comparison")),
        keep=_keep(_section(data, "keep")),
        unstick=_unstick(_section(data, "unstick")),
        owner_lane=_owner_lane(_section(data, "owner_lane")),
    )


def _split(data: dict) -> "Split | None":
    """`split:`, strict; None unless `enabled: true`."""
    _only(data, SPLIT_DEFAULTS, "split")
    if not _flag(data.get("enabled", SPLIT_DEFAULTS["enabled"]), "`split.enabled`"):
        for key in SPLIT_RANGES:
            if key in data:
                _number(data[key], *SPLIT_RANGES[key], f"`split.{key}`")
        return None
    return Split(**{key: (_limit if key in ("per_tick", "per_day", "starts_per_day") else _number)(data.get(key, SPLIT_DEFAULTS[key]), *SPLIT_RANGES[key], f"`split.{key}`") for key in SPLIT_RANGES})


def _groom(data: dict) -> "Groom | None":
    """`groom:`, strict; None unless `enabled: true`."""
    _only(data, GROOM_DEFAULTS, "groom")
    for key in GROOM_RANGES:
        if key in data:
            _number(data[key], *GROOM_RANGES[key], f"`groom.{key}`")
    for key in ("public_mode", "general_mode"):
        if key in data:
            _groom_mode(data[key], key)
    if not _flag(data.get("enabled", GROOM_DEFAULTS["enabled"]), "`groom.enabled`"):
        return None
    return Groom(**{key: _number(data.get(key, GROOM_DEFAULTS[key]), *GROOM_RANGES[key], f"`groom.{key}`") for key in GROOM_RANGES},
                 close_done=_flag(data.get("close_done", GROOM_DEFAULTS["close_done"]), "`groom.close_done`"),
                 public=_flag(data.get("public", GROOM_DEFAULTS["public"]), "`groom.public`"),
                 fill=_flag(data.get("fill", GROOM_DEFAULTS["fill"]), "`groom.fill`"),
                 free_idle=_from(data.get("free_idle", GROOM_DEFAULTS["free_idle"]), "`groom.free_idle`"),
                 public_mode=_groom_mode(data.get("public_mode", GROOM_DEFAULTS["public_mode"]), "public_mode"),
                 general_mode=_groom_mode(data.get("general_mode", GROOM_DEFAULTS["general_mode"]), "general_mode"))


def _owner_lane(data: dict) -> "OwnerLane | None":
    """`owner_lane:`, strict; None unless `enabled: true`."""
    _only(data, OWNER_LANE_KEYS, "owner_lane")
    logins = data.get("logins", [])
    if not isinstance(logins, list) or len(logins) > 20 or not all(isinstance(n, str) and 2 <= len(n) <= 60 and "\n" not in n for n in logins):
        raise PolicyError("`owner_lane.logins` is a list of at most 20 account names (2 to 60 characters each)")
    retry = _flag(data.get("retry_failed_runs", True), "`owner_lane.retry_failed_runs`")
    if not _flag(data.get("enabled", False), "`owner_lane.enabled`"):
        return None
    return OwnerLane(logins=tuple(logins), retry_failed_runs=retry)


def _model_comparison(data: dict) -> "tuple | None":
    """`model_comparison:`, strict; None unless `enabled: true`."""
    _only(data, MODEL_COMPARISON_DEFAULTS, "model_comparison")
    numbers = {key: _number(data.get(key, MODEL_COMPARISON_DEFAULTS[key]), *MODEL_COMPARISON_RANGES[key], f"`model_comparison.{key}`")
               for key in MODEL_COMPARISON_RANGES}
    if not _flag(data.get("enabled", MODEL_COMPARISON_DEFAULTS["enabled"]), "`model_comparison.enabled`"):
        return None
    return tuple(sorted(numbers.items()))


def _keep(data: dict) -> "Keep | None":
    """`keep:`, strict; None unless `enabled: true`."""
    _only(data, KEEP_DEFAULTS, "keep")
    numbers = {key: (_limit if key == "per_day" else _number)(data.get(key, KEEP_DEFAULTS[key]), *KEEP_RANGES[key], f"`keep.{key}`") for key in KEEP_RANGES}
    if not _flag(data.get("enabled", KEEP_DEFAULTS["enabled"]), "`keep.enabled`"):
        return None
    return Keep(**numbers)


def _unstick(data: dict) -> "Unstick | None":
    """`unstick:`, strict; None unless `enabled: true`."""
    _only(data, UNSTICK_DEFAULTS, "unstick")
    numbers = {key: (_limit if key == "per_day" else _number)(data.get(key, UNSTICK_DEFAULTS[key]), *UNSTICK_RANGES[key], f"`unstick.{key}`") for key in UNSTICK_RANGES}
    if not _flag(data.get("enabled", UNSTICK_DEFAULTS["enabled"]), "`unstick.enabled`"):
        return None
    old = data.get("old_leftovers", UNSTICK_DEFAULTS["old_leftovers"])
    if not isinstance(old, list) or not all(isinstance(card, str) and re.fullmatch(r"all|[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}", card) for card in old):
        raise PolicyError("`unstick.old_leftovers` is a list of tickets, each `<repository>#<number>`, or `all`")
    return Unstick(**numbers, old_leftovers=tuple(old), ladder=_flag(data.get("ladder", UNSTICK_DEFAULTS["ladder"]), "`unstick.ladder`"),
                   stall=_flag(data.get("stall", UNSTICK_DEFAULTS["stall"]), "`unstick.stall`"),
                   look=_flag(data.get("look", UNSTICK_DEFAULTS["look"]), "`unstick.look`"))


def _groom_mode(value, key: str) -> str:
    if value not in GROOM_PUBLIC_MODES:
        raise PolicyError(f"`groom.{key}` must be propose or start")
    return value


def _learning(data) -> Learning:
    """`learning:`, strict: `enabled`, `min_answers` (10 to 500), and
    `agreement_percent` (80 to 100), each with its default."""
    if not isinstance(data, dict):
        raise PolicyError("`learning` must be a mapping")
    _only(data, ("enabled", "min_answers", "agreement_percent"), "learning")
    return Learning(enabled=_flag(data.get("enabled", False), "`learning.enabled`"),
                    **{key: _number(data.get(key, default), *LEARNING_RANGES[key], f"`learning.{key}`")
                       for key, default in (("min_answers", 30), ("agreement_percent", 95))})


TRIAGE_ROLES = ("coordinator",)          # config.ROLES: a person in business.yml `people` with this role
LEAD_PER_DAY = (0, 1000)


def _paths(value, what: str) -> tuple:
    if not isinstance(value, list) or len(value) > MAX_PATHS or len(set(value)) != len(value) or not all(isinstance(p, str) and path_ok(p) for p in value):
        raise PolicyError(f"{what} must be a list of up to {MAX_PATHS} different path patterns")
    return tuple(value)


def _triage(data, ask_kinds: tuple, never_kinds: tuple, start_kinds: tuple) -> Triage:
    """`triage:`, strict. The kinds that need a person (`always_ask`) are
    split: the ones `triage.roles.coordinator.kinds` names are the
    coordinator's, every other one the owner's (so a kind named nowhere
    never leaks downward). What is only the owner's stays his: the
    coordinator's list may not name a `never` kind or one of
    `triage.owner.kinds`; and an owner's kind may not be one that starts by
    itself (it would never ask him)."""
    if not isinstance(data, dict):
        raise PolicyError("`triage` must be a mapping")
    _only(data, ("owner", "roles", "lead"), "triage")
    owner, roles, lead = (_section(data, name) for name in ("owner", "roles", "lead"))
    _only(owner, ("kinds", "paths"), "triage.owner")
    _only(roles, TRIAGE_ROLES, "triage.roles")
    _only(lead, ("enabled", "per_day", "wanted", "alike"), "triage.lead")
    alike = lead.get("alike", [])
    if not isinstance(alike, list) or not all(isinstance(ref, str) and re.fullmatch(r"all|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}", ref) for ref in alike):
        raise PolicyError("`triage.lead.alike` is a list of tickets, each `<PROJECT>-<number>`, or `all`")
    owner_kinds = _words(owner.get("kinds", []), _KIND, "`triage.owner.kinds`")
    starting = sorted(set(owner_kinds) & set(start_kinds))
    if starting:
        raise PolicyError(f"`triage.owner.kinds` may not list a kind that starts by itself: {', '.join(starting)}")
    coordinator = None
    if "coordinator" in roles:
        role = roles["coordinator"]
        if not isinstance(role, dict):
            raise PolicyError("`triage.roles.coordinator` must be a mapping")
        _only(role, ("kinds", "paths", "repos"), "triage.roles.coordinator")
        kinds = _words(role.get("kinds", []), _KIND, "`triage.roles.coordinator.kinds`")
        theirs = sorted(set(kinds) & (set(never_kinds) | set(owner_kinds)))
        if theirs:
            raise PolicyError(f"`triage.roles.coordinator.kinds` may not list what is the owner's: {', '.join(theirs)}")
        coordinator = Role(kinds=kinds, paths=_paths(role.get("paths", []), "`triage.roles.coordinator.paths`"),
                           repos=_words(role.get("repos", []), _REPO_GLOB, "`triage.roles.coordinator.repos`"))
    return Triage(owner_kinds=owner_kinds, owner_paths=_paths(owner.get("paths", []), "`triage.owner.paths`"), coordinator=coordinator,
                  lead_enabled=_flag(lead.get("enabled", False), "`triage.lead.enabled`"),
                  lead_per_day=_limit(lead.get("per_day", 30), *LEAD_PER_DAY, "`triage.lead.per_day`"),
                  wanted=_wanted(lead.get("wanted", ["owner"])), alike=tuple(alike))


def _wanted(value) -> tuple:
    if not isinstance(value, list) or len(set(map(str, value))) != len(value) or not all(who in MAY_BE_WANTED for who in value):
        raise PolicyError(f"`triage.lead.wanted` is a list of {', '.join(MAY_BE_WANTED)}")
    return tuple(value)


def load(path: str | None = None) -> Policy:
    with open(path or os.path.join(repo_root(), "policy.yml"), encoding="utf-8") as handle:
        return parse(handle.read())


# ------------------------------------------------------------ the request

def path_ok(path) -> bool:
    """A declared path as a start request and the Lead ledger may carry it."""
    return isinstance(path, str) and bool(_PATH.match(path)) and globs.valid(path)


def _text(value, low: int, high: int, what: str, one_line: bool = False) -> str:
    if not isinstance(value, str) or not low <= len(value) <= high or _CONTROL.search(value) or (one_line and ("\n" in value or "\r" in value)):
        raise RequestError(f"`{what}` is not {'one line of ' if one_line else ''}text of {low} to {high} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise RequestError(f"`{what}` is not Unicode text") from None
    return value


_REQUEST_KEYS = frozenset({"request_id", "business", "kind", "repo", "title", "body", "paths", "size", "source", "agreement", "decided_at"})


def _whole(value, low: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value < 2 ** 62


def _resolution(resolution, sig, business: str, provenance: str) -> None:
    """The session store's resolution of an answer, shaped exactly as the
    store signs it, for this business, an answer that can be followed
    (`choose` or `alternative`), by the role the provenance names; and its
    signature's shape. The signature itself is not checked here."""
    if not isinstance(resolution, dict) or (set(resolution) != _RESOLUTION_KEYS and set(resolution) != _RESOLUTION_KEYS | {"relayed_by"}):
        raise RequestError("`resolution` has exactly the fields the session store signs")
    if not isinstance(sig, str) or not _ANSWER_SIG.match(sig):
        raise RequestError("`sig` is an ed25519 signature")
    for key, regex in (("request_id", _ANSWER_REQUEST), ("short_id", _ANSWER_SHORT), ("choice", _ANSWER_OPTION), ("answered_by", _ANSWER_SUB),
                       ("answered_at", _ANSWER_TIME)):
        if not isinstance(resolution[key], str) or not regex.match(resolution[key]):
            raise RequestError(f"`resolution.{key}` has an unexpected shape")
    if resolution["v"] != 1 or not _whole(resolution["v"], 1) or not _whole(resolution["version"], 1):
        raise RequestError("`resolution.v` is 1 and `resolution.version` a whole number")
    if resolution["tenant"] != business:
        raise RequestError("`resolution.tenant` is the request's business")
    if resolution["option_kind"] not in _ANSWER_KINDS:
        raise RequestError("only an answer that chose an option or an alternative is a start request")
    if resolution["role"] != ANSWER_PROVENANCES[provenance]:
        raise RequestError("`source.provenance` names the role of whoever answered")
    if resolution["via"] not in _ANSWER_VIAS:
        raise RequestError("`resolution.via` has an unexpected value")
    device = resolution["device"]
    if device is not None and (not isinstance(device, str) or not _ANSWER_DEVICE.match(device)):
        raise RequestError("`resolution.device` has an unexpected shape")
    if "relayed_by" in resolution and (not isinstance(resolution["relayed_by"], str) or not _ANSWER_WRITER.match(resolution["relayed_by"])):
        raise RequestError("`resolution.relayed_by` has an unexpected shape")
    event = resolution["event"]
    if (not isinstance(event, dict) or set(event) != {"session_id", "seq"} or not isinstance(event["session_id"], str)
            or not _ANSWER_SESSION.match(event["session_id"]) or not _whole(event["seq"], 1)):
        raise RequestError("`resolution.event` is the session and the place of the answer")


def waiting(lead, *kinds: str) -> list[dict]:
    """The lead's waiting requests of these kinds, unread, in the order the
    broker served them: every one, however many of other kinds wait before
    them. The one way to pick requests by kind. A reader that cut the whole
    list first left answers unread behind the others (2026-12-28: the size
    check looked at the first 30 of 108, and eight tickets started without the
    answer it had). A limit, where one is needed, goes on what this returns;
    the broker keeps at most 500 per business (MAX_LEAD_PENDING)."""
    return [raw for raw in (lead or {}).get("requests") or [] if isinstance(raw, dict) and raw.get("kind") in kinds]


def parse_request(data) -> dict:
    """A start request as the lead sends it, strict: exactly these fields,
    each of its kind and within its size. What comes back is the same
    request; anything else raises RequestError and the request is dropped.

    A request that follows an answer in the session store (provenance
    `request_answer_owner` or `request_answer_member`) carries two fields
    more, the store's signed `resolution` and its `sig`; no other request
    carries either.

    Its text (the title, the brief, the owner's quote) is text a person or
    a model wrote. Nothing here trusts it: `check` reads none of it."""
    ticket = isinstance(data, dict) and data.get("kind") == TICKET_KIND
    words = isinstance(data, dict) and data.get("kind") == WORDS_KIND
    parts = isinstance(data, dict) and data.get("kind") == PARTS_KIND
    keep = isinstance(data, dict) and data.get("kind") == KEEP_KIND
    unstick = isinstance(data, dict) and data.get("kind") == UNSTICK_KIND
    restart = isinstance(data, dict) and data.get("kind") == RESTART_KIND
    question = isinstance(data, dict) and data.get("kind") == QUESTION_KIND
    if question and data.get("decision") == QUESTION_ASKED:
        # The lead's question about a tracker item, open in the session store
        # (docs/lead.md, "Questions for the founders"): which item, and the
        # question's words as the body, for one comment on the item.
        if set(data) - {"reask", "retitle"} != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "question" or data["paths"] != [] \
                or data["size"] != 1 or data["repo"] != "" or data.get("reask", True) is not True:
            raise RequestError("an asked question has the start request's fields with an empty repo, no paths and size 1, plus target "
                               "`question`, key and decision `asked` (and `reask: true` when it is asked again for its `reask` label)")
        # The item's title rewritten for its figures (docs/lead.md, "The item's title"): the old one and the new.
        retitle = data.get("retitle")
        if retitle is not None and (not isinstance(retitle, dict) or set(retitle) != {"was", "title"}
                                    or not all(isinstance(retitle[k], str) and 1 <= len(retitle[k]) <= 255 and "\n" not in retitle[k]
                                               and not _CONTROL.search(retitle[k]) for k in ("was", "title")) or retitle["was"] == retitle["title"]):
            raise RequestError("`retitle` is {was, title}: the item's old title and its new one, each one line of 1 to 255 characters, not the same")
        if not isinstance(data["key"], str) or not _QUESTION_KEY.match(data["key"]):
            raise RequestError("`key` is a tracker item's key")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != QUESTION_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a question request's provenance is `lead_question`")
    elif question and "by" in data:
        # VECTOR's own decision on an item that waits on a founder but is not
        # theirs alone (docs/lead.md, "Who decides"): which item, what it
        # means, the comment as the body, the repository its go names. No
        # signed answer: the tick acts only on an item VECTOR decides, by
        # code (founderq.who_decides), never on what the lead says it is.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision", "by"} or data["target"] != "question" or data["paths"] != [] \
                or data["size"] != 1 or data["by"] != QUESTION_BY_LEAD:
            raise RequestError("VECTOR's decision has the start request's fields with no paths and size 1, plus target `question`, key, decision "
                               "and by `lead`")
        if not isinstance(data["key"], str) or not _QUESTION_KEY.match(data["key"]) or data["decision"] not in QUESTION_DECISIONS:
            raise RequestError("`key` is a tracker item's key and `decision` one of " + ", ".join(QUESTION_DECISIONS))
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != QUESTION_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a question request's provenance is `lead_question`")
    elif question:
        # A founder's answer to the lead's question about a tracker item
        # (docs/lead.md, "Questions for the founders"): which item, what the
        # answer means, the comment as the body, the store's signed answer.
        # Nothing it would touch: the tick checks it by code (founderq.py).
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision", "resolution", "sig"} or data["target"] != "question" or data["paths"] != [] \
                or data["size"] != 1:
            raise RequestError("a question request has the start request's fields with no paths and size 1, plus target `question`, key, decision, "
                               "resolution and sig")
        if not isinstance(data["key"], str) or not _QUESTION_KEY.match(data["key"]) or data["decision"] not in QUESTION_DECISIONS:
            raise RequestError("`key` is a tracker item's key and `decision` one of " + ", ".join(QUESTION_DECISIONS))
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != QUESTION_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a question request's provenance is `lead_question`")
        resolution = data["resolution"]
        if not isinstance(resolution, dict) or resolution.get("role") not in ("owner", "member") or resolution.get("option_kind") not in QUESTION_OPTION_KINDS:
            raise RequestError("a question's answer is an owner's or a member's, never the lead's")
        choices = resolution.get("choices", [resolution.get("choice")])
        if not isinstance(choices, list) or not 1 <= len(choices) <= 5 or choices[0] != resolution.get("choice") \
                or not all(isinstance(c, str) and _ANSWER_OPTION.match(c) for c in choices):
            raise RequestError("`resolution.choices` starts with its choice")
        _resolution({k: v for k, v in resolution.items() if k != "choices"} | {"option_kind": "choose", "role": "owner"}, data["sig"], data["business"],
                    "request_answer_owner")
    elif unstick:
        # The lead's move on a stopped ticket (docs/lead.md, "Moving stopped
        # work on"): which ticket and window (its key), the move, and its
        # words as the body. No repository, nothing it would touch: the tick
        # checks the move by code (agentlib/unstickplan.py) before anything changes.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "unstick" or data["paths"] != [] \
                or data["size"] != 1 or data["repo"] != "":
            raise RequestError("an unstick request has the start request's fields with an empty repo, no paths and size 1, plus target `unstick`, "
                               "key and decision")
        if not isinstance(data["key"], str) or not _UNSTICK_KEY.match(data["key"]) or data["decision"] not in UNSTICK_MOVES:
            raise RequestError("`key` is a stopped ticket's unstick key and `decision` one of " + ", ".join(UNSTICK_MOVES))
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != UNSTICK_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("an unstick request's provenance is `lead_unstick`, and its readings agreed")
    elif restart:
        # A founder's "restart GS-n" to VECTOR: the session as it
        # was named, its ticket (`org/repo#n`), the hour (its key, of that
        # ticket). The tick checks the ticket like a person's start label.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision", "session", "ticket"} or data["target"] != "restart" or data["paths"] != [] \
                or data["size"] != 1 or data["decision"] != "restart":
            raise RequestError("a restart request has the start request's fields with no paths and size 1, plus target `restart`, key, decision "
                               "`restart`, session and ticket")
        keyed = _RESTART_KEY.match(data["key"]) if isinstance(data["key"], str) else None
        named = _RESTART_TICKET.match(data["ticket"]) if isinstance(data["ticket"], str) else None
        if keyed is None or named is None or keyed.groups() != named.groups()[1:] or data["repo"] != named.group(2):
            raise RequestError("`key` is restart/<repo>#<n>/<hour> of the `ticket` (`org/repo#n`) it names, and `repo` is that repository")
        if not isinstance(data["session"], str) or not _RESTART_SESSION.match(data["session"]):
            raise RequestError("`session` is the session as it was named, GS-n")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != RESTART_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a restart request's provenance is `lead_restart`")
    elif keep:
        # The card keeper's reading (docs/lead.md, "Keeping the cards true"):
        # which card and window (its key), the verdict, the line as the
        # body, the pull request it cites (`done`) and the lane it names
        # (`agent`). No repository, nothing it would touch: the tick checks
        # the claim by code before anything changes.
        if set(data) - {"sided", "read"} != _REQUEST_KEYS | {"target", "key", "decision", "evidence", "lane"} or data["target"] != "keep" or data["paths"] != [] \
                or data["size"] != 1 or data["repo"] != "":
            raise RequestError("a keep request has the start request's fields with an empty repo, no paths and size 1, plus target `keep`, key, "
                               "decision, evidence and lane")
        if not isinstance(data["key"], str) or not _KEEP_KEY.match(data["key"]) or data["decision"] not in KEEP_VERDICTS + KEEP_READ:
            raise RequestError("`key` is a card's keeper key and `decision` one of " + ", ".join(KEEP_VERDICTS + KEEP_READ))
        if not isinstance(data["evidence"], str) or not _KEEP_EVIDENCE.match(data["evidence"]) or (data["decision"] == "done") != bool(data["evidence"]):
            raise RequestError("`evidence` is the merged pull request (`repo#n`) a `done` cites, and empty otherwise")
        if data["lane"] not in (("coordinator", "lead") if data["decision"] == "agent" else ("",)):
            raise RequestError("`lane` is coordinator or lead for `agent`, and empty otherwise")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != KEEP_PROVENANCE:
            raise RequestError("a keep request's provenance is `lead_keep`")
        if data.get("agreement") not in (("split",) if data["decision"] in KEEP_READ else ("agreed", "split")):
            raise RequestError("a keep request's `agreement` is agreed, or split when the two readings differed")
        if "sided" in data and (data["sided"] not in KEEP_SIDED or data["agreement"] != "split" or data["decision"] in KEEP_READ):
            raise RequestError("`sided` is own, other or neither, on a verdict given after the two readings differed")
        if "read" in data and not (isinstance(data["read"], str) and re.fullmatch(r"[0-9a-f]{16}", data["read"]) and data["agreement"] == "split"):
            raise RequestError("`read` names the words a reading saw, when the two readings differed")
    elif words:
        # The lead's "Done when" line for a tracker item: which item (its
        # key), the line as the body. No repository, nothing it would touch.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "words" or data["paths"] != [] or data["size"] != 1 \
                or data["repo"] != "":
            raise RequestError("a words request has the start request's fields with an empty repo, no paths and size 1, plus target `words`, key "
                               "and decision")
        if not isinstance(data["key"], str) or not _WORDS_KEY.match(data["key"]) or data["decision"] not in ("done_when", "facts", "general"):
            raise RequestError("`key` is a tracker item's key and `decision` is done_when, facts or general")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != WORDS_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a words request's provenance is `lead_words`")
    elif parts:
        # The lead's parts of an item that names several repositories: which
        # item (its key), the parts as JSON in the body. No repository of its
        # own, nothing it would touch: the tick checks every part first.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "parts" or data["paths"] != [] or data["size"] != 1 \
                or data["repo"] != "":
            raise RequestError("a parts request has the start request's fields with an empty repo, no paths and size 1, plus target `parts`, key "
                               "and decision")
        if not isinstance(data["key"], str) or not _WORDS_KEY.match(data["key"]) or data["decision"] != "parts":
            raise RequestError("`key` is a tracker item's key and `decision` is parts")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != PARTS_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a parts request's provenance is `lead_parts`")
    elif isinstance(data, dict) and data.get("kind") == SIZE_KIND:
        # The size check's reading of a ticket (docs/how-it-works.md, "The
        # size check"): which check (its key), the reading, and the answer
        # as the body. Nothing it would touch; the tick decides by code.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "size" or data["paths"] != [] or data["size"] != 1:
            raise RequestError("a size request has the start request's fields with no paths and size 1, plus target `size`, key and decision")
        if not isinstance(data["key"], str) or not _SIZE_KEY.match(data["key"]) or data["decision"] not in SIZE_VERDICTS:
            raise RequestError("`key` is a size check's key and `decision` one of " + ", ".join(SIZE_VERDICTS))
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != SIZE_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a size request's provenance is `lead_size`")
    elif isinstance(data, dict) and data.get("kind") == PLAN_KIND:
        # A big ticket's plan: which ticket and labelling (its
        # key), `plan` with the plan, its definition of done and its review
        # as JSON in the body, or `unknown` with why. Nothing it would touch;
        # the tick reads the body strictly (sizecheck.parse_plan).
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "plan" or data["paths"] != [] or data["size"] != 1:
            raise RequestError("a plan request has the start request's fields with no paths and size 1, plus target `plan`, key and decision")
        if not isinstance(data["key"], str) or not _PLAN_KEY.match(data["key"]) or data["decision"] not in PLAN_DECISIONS:
            raise RequestError("`key` is a big ticket's plan key and `decision` one of " + ", ".join(PLAN_DECISIONS))
        if data["key"].split("/")[1] != data["repo"]:
            raise RequestError("a plan request's repo is the one its key names")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != PLAN_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a plan request's provenance is `lead_plan`")
    elif isinstance(data, dict) and data.get("kind") == TRIAGE_KIND:
        # The lead's decision on a routine proposal (docs/lead.md,
        # "Triage"): which proposal (its key), accept, decline or ask, and
        # the reason as the body. No paths, nothing it would touch.
        if set(data) != _REQUEST_KEYS | {"target", "key", "decision"} or data["target"] != "triage" or data["paths"] != [] or data["size"] != 1:
            raise RequestError("a triage request has the start request's fields with no paths and size 1, plus target `triage`, key and decision")
        if not isinstance(data["key"], str) or not _TRIAGE_KEY.match(data["key"]) or data["decision"] not in ("accept", "decline", "ask"):
            raise RequestError("`key` is a proposal's key and `decision` one of accept, decline, ask")
        if not isinstance(data["source"], dict) or data["source"].get("provenance") != TRIAGE_PROVENANCE or data.get("agreement") != "agreed":
            raise RequestError("a triage request's provenance is `lead_triage`, and its readings agreed")
    elif ticket:
        # A tracker item (docs/lead.md, "Tickets"): its target and assignee,
        # no repository and no paths. Never an answer's follow-up.
        if set(data) != _REQUEST_KEYS | {"target", "assignee"} or data["target"] != "tracker" or data["repo"] != "" or data["paths"] != []:
            raise RequestError("a ticket request has the start request's fields with an empty repo and no paths, plus target `tracker` and assignee")
        if not isinstance(data["assignee"], str) or (data["assignee"] and not _ASSIGNEE.match(data["assignee"])):
            raise RequestError("`assignee` is a name or empty")
    elif not isinstance(data, dict) or (set(data) != _REQUEST_KEYS and set(data) != _REQUEST_KEYS | {"resolution", "sig"}):
        raise RequestError("a start request has exactly: request_id, business, kind, repo, title, body, paths, size, source, agreement, decided_at "
                           "(and, following an answer, resolution and sig)")
    source = data["source"]
    if not isinstance(source, dict) or set(source) != {"intake_id", "provenance", "quote"}:
        raise RequestError("`source` has exactly: intake_id, provenance, quote")
    for value, regex, what in ((data["request_id"], _HEX32, "request_id"), (data["business"], re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$"), "business"),
                               (data["kind"], _KIND, "kind"), (data["repo"], re.compile(r"^$") if ticket or words or parts or keep or unstick
                                                               else re.compile(r"^(?:[A-Za-z0-9._-]{1,45})?$") if question else NAME_RE, "repo"),
                               (source["intake_id"], _HEX32, "source.intake_id"),
                               (source["provenance"], _PROVENANCE, "source.provenance"), (data["decided_at"], _TIME, "decided_at")):
        if not isinstance(value, str) or not regex.match(value):
            raise RequestError(f"`{what}` has an unexpected shape")
    if data["repo"] in (".", ".."):
        raise RequestError("`repo` has an unexpected shape")
    # `one-reading` (docs/lead.md, "One reading is not two"): the frontier's answer came from the local
    # model's family. Every check below acts on `agreed` alone, by equality, so it is never agreement.
    if data["agreement"] not in ("agreed", "split", "one-reading"):
        raise RequestError("`agreement` is `agreed`, `split` or `one-reading`")
    paths = data["paths"]
    if (not isinstance(paths, list) or len(paths) > MAX_PATHS or len(set(paths)) != len(paths)
            or not all(path_ok(path) for path in paths)):
        raise RequestError(f"`paths` is a list of at most {MAX_PATHS} different repository paths or globs")
    size = data["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_SIZE:
        raise RequestError(f"`size` is a whole number of changed lines, 1 to {MAX_SIZE}")
    _text(data["title"], MIN_TITLE, MAX_TITLE, "title", one_line=True)
    _text(data["body"], 1, MAX_BODY, "body")
    _text(source["quote"], 1, MAX_QUOTE, "source.quote")
    if question:
        return data
    answer = source["provenance"] in ANSWER_PROVENANCES
    if (ticket or words or parts or keep or unstick or restart) and answer:
        raise RequestError("a ticket request is the owner's own words, never an answer's follow-up")
    if answer != ("resolution" in data):
        raise RequestError("a resolution comes with an answer's provenance, and only with it")
    if answer:
        _resolution(data["resolution"], data["sig"], data["business"], source["provenance"])
    return data


# --------------------------------------------------------------- deciding

def ask_path(cfg: Config, path: str) -> bool:
    """Is this path one the lead always asks about? High-risk by
    business.yml, or who-owns-what, the licence, CI or SQL, or a reserved
    matter by its name (`highrisk.RESERVED`: the list the commit is held to too). `./x` is `x`."""
    path = re.sub(r"\A(?:\./+)+", "", path)
    return cfg.high_risk(path) or _reserved(path)


def _reserved(path: str) -> bool:
    from . import highrisk   # here, not at the top: the desk's image is built again for each file this module loads, and the desk never asks this
    return controlpaths.workflow_file(path) or highrisk.reserved(path)


def _probe(pattern: str) -> str:
    return "/".join(re.sub(r"\*+|\?", "x", part) if part not in ("**", "*") else "x" for part in pattern.split("/"))


def reserved_glob(pattern: str) -> bool:
    """Is this declared path, a file or a glob, one no code may start work on
    unasked (payments, secrets, access, migrations, Terraform, CI, the
    licence), whatever business.yml lists? Narrower than `ask_glob`: a high-risk
    path of business.yml alone (`helm/**`) does not count."""
    pattern = re.sub(r"\A(?:\./+)+", "", pattern)
    return _reserved(pattern) or _reserved(_probe(pattern))


def ask_glob(cfg: Config, pattern: str) -> bool:
    """The same question for a declared path, which may be a glob: asked of
    the glob with every wildcard read as a plain name. (`helm/**` is
    `helm/x`; `docs/**/*.sql` is `docs/x/x.sql`.) A glob can still match a
    file this does not see, `db/**` a `.sql` file: the work run's own check
    refuses the commits then (`lead_scope`: agentlib/leadtickets.py `scope_refusal`)."""
    return ask_path(cfg, pattern) or ask_path(cfg, _probe(pattern))


def repo_public(repo: dict | None) -> bool:
    """Can anyone read this repository? Asked of what GitHub says of it.
    Anything but a plain `private: true` (and not `visibility: public`) is
    public: a repository whose visibility is not known gets nothing filed
    that the owner said in private."""
    if not isinstance(repo, dict):
        return True
    return repo.get("private") is not True or repo.get("visibility") == "public"


# A lead tracker item past the day's cap waits for room (planner `lead_ticket`), never dropped.
TICKET_WAIT_RULES = ("tracker-items.proposals_per_day", "tracker-items.per_day")
# The rules by which a lead tracker item the lead accepted is not filed (the shift doctor's `unfiled_tickets`).
TICKET_NEVER_RULES = ("no-tracker", "policy-unreadable", "tracker-items.proposals-off", "proposal-shape", "review-by-passed",
                      "tracker-items.per_intake", "tracker-items-off", "readings-split", "provenance", "not-a-ticket") + TICKET_WAIT_RULES


def capped(outcome: str, rule: str, policy: Policy | None, counters: Counters) -> tuple[str, str]:
    """The caps on how much the lead may have filed at all, whatever the
    outcome would be: past `limits.per_intake` tickets from one message, or
    past `limits.proposals_per_day` proposals in 24 hours, nothing more is
    filed (`never`, rule `proposal-cap`). A request can always be asked
    again later; a flood of issues cannot be taken back. With no usable
    policy.yml, the defaults."""
    if outcome == "never":
        return outcome, rule
    per_intake = policy.per_intake if policy else DEFAULTS["limits"]["per_intake"]
    per_day = policy.proposals_per_day if policy else DEFAULTS["limits"]["proposals_per_day"]
    if counters.from_intake >= per_intake or (outcome == "propose" and counters.proposals_today >= per_day):
        return "never", "proposal-cap"
    return outcome, rule


# The kind of an alert's ticket that may start with no paths (Counters.alarm): a fix; never a money
# alert's investigation (kind `ops`, which always asks).
ALARM_KIND = "fix"


def check(request: dict, cfg: Config, policy: Policy, counters: Counters, also_kinds: tuple = ()) -> tuple[str, str]:
    """(outcome, rule) for one request. `rule` is a short word for the line
    of policy that decided; it goes into the ledger and to the owner.

    `also_kinds`: kinds that may start beside `start_alone.kinds` for this
    request alone, which the caller proved (a `writer: lab` job's own
    `content` ticket, LAB_CONTENT_KIND); never one `never` or `always_ask`
    lists, and only for a system-filed ticket.

    In this order: what is never done; what cannot be filed (a repository
    agents do not work on, a public repository, a cap reached); then every
    reason to ask, the general ones first; and only a request that met none
    of them starts."""
    kind = request["kind"]
    if kind in policy.never_kinds:
        return "never", f"never.{kind}"
    also_kinds = tuple(k for k in also_kinds if k not in policy.ask_kinds) if request["source"]["provenance"] in SYSTEM_FILED else ()
    if kind == SCHEDULE_KIND:
        # The control repository is never in scope: a job is decided here.
        return capped(*schedule(request, cfg, policy, counters.today), policy, counters)
    if is_goals_request(request, cfg):
        # The goals: drafted for the owner's yes, merged only on it.
        return capped(*schedule(request, cfg, policy, counters.today, goals=True), policy, counters)
    if not counters.repo_in_scope:
        return "never", "repo-not-in-scope"
    if not counters.repo_private and request["source"]["provenance"] in SYSTEM_FILED:
        # A ticket our own system filed (a ghost's or a scheduled job's):
        # only where `start_alone.public_repos` is on, only a `start_alone`
        # kind (not even a ghost's small follow-up), and then every line
        # below, as in a private repository. Its text was held to the
        # business's private terms before it got here (agentlib/publicguard.py).
        if not policy.public_starts:
            return "propose", "public.off"
        if kind not in policy.start_kinds and kind not in also_kinds:
            return "propose", "public.kind"
    elif not counters.repo_private and policy.public_repos == "never":
        # The ticket carries the brief and the owner's words from his
        # private chat: never in an issue anyone can read.
        return "never", "repo-public"
    return capped(*_decide(request, cfg, policy, counters, also_kinds), policy, counters)


def is_goals_request(request: dict, cfg: Config) -> bool:
    """A `goal-change` for the control repository's goals.md and nothing
    else. Any other `goal-change` is an ask kind like before: proposed."""
    return request["kind"] == GOALS_KIND and request["repo"] == cfg.control_repo and request["paths"] == [GOALS_PATH]


def schedule(request: dict, cfg: Config, policy: Policy | None, today: date | None = None, goals: bool = False) -> tuple[str, str]:
    """A job VECTOR drafted (kind `schedule`). Only ever the control
    repository and one `schedules/<id>.md`. The owner's own words
    (`owner_verified`, `owner_direction`) draft it: `propose`, rule
    `schedule.draft`, which the tick turns into a pull request with the
    file. The owner's answer to the card (`request_answer_owner`) merges
    that draft: `start`, rule `schedule.merge`, unless the lead is switched
    off, past `lead.review_by` or its owner is not allowed, when it only
    proposes (nothing happens; the owner can merge the pull request by
    hand). LEAD_AUTOSTART does not gate it: it is the owner's signed yes to
    one file, not a start the lead decided. A member's answer never merges
    (`schedule.member`, nothing happens), and nothing else does anything.
    With no usable policy.yml, nothing is drafted or merged.

    `goals`: the same for a change to goals.md (rules `goals.draft`,
    `goals.merge`): only the owner changes the goals."""
    word = "goals" if goals else "schedule"
    if request["repo"] != cfg.control_repo:
        return "never", f"{word}-not-control-repo"
    if (request["paths"] != [GOALS_PATH]) if goals else (len(request["paths"]) != 1 or not SCHEDULE_PATH.match(request["paths"][0])):
        return "never", f"{word}-path"
    if policy is None:
        return "never", "policy-unreadable"
    provenance = request["source"]["provenance"]
    if provenance in DRAFT_PROVENANCES:
        return "propose", GOALS_DRAFT if goals else SCHEDULE_DRAFT
    if provenance == "request_answer_member":
        return "propose", f"{word}.member"
    if provenance != "request_answer_owner":
        return "never", f"{word}-provenance"
    if not policy.enabled:
        return "propose", "lead-disabled"
    if policy.expired(today):
        return "propose", "review-by-passed"
    if policy.owner not in cfg.allowed_actors:
        return "propose", "owner-not-allowed"
    return "start", GOALS_MERGE if goals else SCHEDULE_MERGE


def check_ticket(request: dict, policy: Policy, counters: Counters) -> tuple[str, str]:
    """(outcome, rule) for a request to file a tracker item: `file` or
    `never`. Never a start, never the ready label: an item is for people.
    Both readings must agree (on the kind, the title and the assignee:
    the lead sends `agreed` only then); the provenance must be one
    `tracker_items` lists; and the caps hold (`per_intake`, `per_day`)."""
    if not counters.tracker_configured:
        return "never", "no-tracker"
    if request["source"]["provenance"] in CHANNEL_PROPOSALS:
        # A proposal, by contract: one per message, within the day's proposals.
        if not policy.tracker_proposals:
            return "never", "tracker-items.proposals-off"
        if request["agreement"] != "agreed" or request["assignee"]:
            return "never", "proposal-shape"
        if policy.expired(counters.today):
            return "never", "review-by-passed"
        if counters.items_from_intake >= 1:
            return "never", "tracker-items.per_intake"
        if counters.items_today >= policy.proposals_per_day:
            return "never", "tracker-items.proposals_per_day"
        return "file", "tracker_items.proposal"
    if not policy.tracker_enabled:
        return "never", "tracker-items-off"
    if request["agreement"] != "agreed":
        return "never", "readings-split"
    if request["source"]["provenance"] not in policy.tracker_provenance or request["source"]["provenance"] in PROPOSE_ONLY:
        return "never", "provenance"
    if policy.expired(counters.today):
        return "never", "review-by-passed"
    if counters.items_from_intake >= policy.tracker_per_intake:
        return "never", "tracker-items.per_intake"
    if counters.items_today >= policy.tracker_per_day:
        return "never", "tracker-items.per_day"
    return "file", "tracker_items"


def _decide(request: dict, cfg: Config, policy: Policy, counters: Counters, also_kinds: tuple = ()) -> tuple[str, str]:
    kind, repo = request["kind"], request["repo"]
    ghost_follow_up = request["source"]["provenance"] == GHOST_FILED and kind == GHOST_FOLLOW_UP
    if kind in policy.ask_kinds and not ghost_follow_up:
        return "propose", f"always_ask.{kind}"
    if kind not in policy.start_kinds and kind not in also_kinds and not ghost_follow_up:
        return "propose", "kind-unknown"
    if ghost_follow_up and request["size"] > policy.ghost_limit("follow_up_lines"):
        return "propose", "ghost.follow-up-size"
    if request["agreement"] != "agreed":
        return "propose", "readings-split"
    if request["source"]["provenance"] not in policy.provenance or request["source"]["provenance"] in PROPOSE_ONLY:
        return "propose", "provenance"
    if not policy.enabled:
        return "propose", "lead-disabled"
    if policy.expired(counters.today):
        return "propose", "review-by-passed"
    if not counters.autostart:
        return "propose", "autostart-off"
    if policy.owner not in cfg.allowed_actors:
        return "propose", "owner-not-allowed"
    if any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for pattern in policy.exclude_repos):
        return "propose", "repo-always-ask"
    paths = request["paths"]
    if not paths and not (counters.alarm and kind == ALARM_KIND):
        return "propose", "no-paths"
    if not all(globs.concrete(path) for path in paths):
        return "propose", "paths-too-wide"
    scope = next(((repos, allowed) for name, repos, allowed in policy.kind_scopes if name == kind), None)
    if scope is not None:
        # A kind that is small and repeatable only where it is (a theme
        # template for one tool): its repositories, its paths, nothing else.
        repos, allowed = scope
        if not any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for pattern in repos) or \
                not all(any(globs.match(pattern, path) for pattern in allowed) for path in paths):
            return "propose", f"kind_scopes.{kind}"
    if any(ask_glob(cfg, path) for path in paths):
        return "propose", "path-always-ask"
    if request["size"] > policy.max_changed_lines:
        return "propose", "size"
    if policy.need_checks and not counters.repo_has_checks:
        return "propose", "repo-has-no-checks"
    # With `open_at_once: slots` and no count of the slots, nothing starts: the room is never assumed.
    open_limit = counters.open_limit if counters.open_limit is not None else 0 if policy.open_follows_slots else policy.open_at_once
    for rule, count, limit in (("limit.starts_per_day", counters.starts_today, policy.starts_per_day), ("limit.open_at_once", counters.open, open_limit),
                               ("limit.per_repo_at_once", counters.open_in_repo, policy.per_repo_at_once)):
        if count >= limit:
            return "propose", rule
    return "start", f"start_alone.{kind}"
