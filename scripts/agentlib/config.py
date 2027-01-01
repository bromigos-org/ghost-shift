"""Loads and validates `business.yml`: the one file that makes this repo a
particular business's agents. Everything else is generic."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import envfit, filing as filing_mod, geminiapi, gitmirror, globs, miniyaml, orgrule, outsidelane, workorder, worth as worth_mod, writerfallback

__all__ = ["Config", "ConfigError", "START_FREE", "SettingsUnread", "start_settings", "ShellSet", "SHELL_ARCHES", "CONTROL_CLOSED", "CONTROL_GATED", "control_closed", "control_gated", "PlaneTickets", "PlaneProject", "TrackerTickets", "TrackerProject", "TRACKERS", "load", "parse", "repo_root", "settings_digest", "NAME_RE", "ACCOUNT_SOURCES", "PLANE_EVENTS",
           "GhostSettings", "parse_ghosts", "GHOST_ID_RE"]

# GitHub repository and label-safe names. Used to validate every name that
# ends up in a URL, a run name or a workflow input.
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,50}$")
_RUNNER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_GLOB_RE = re.compile(r"^[A-Za-z0-9._*?-]{1,100}$")
_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._/-]*)?$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{0,80}$")
_ROUTE_RE = re.compile(r"[a-z][a-z0-9_]{0,14}\.[smlu]")      # a ticket's route (agentlib/labroute.py)

LABEL_KEYS = ("ready", "filed", "pr", "working", "stuck", "blocked", "digest", "state")
# Labels a business.yml may leave out, with what they are then called.
# `lead`: on every ticket the lead asked for (docs/lead.md).
# `plane`: on every issue the system files for a Plane work item (docs/plane.md).
# `linear`: on every issue the system files for a Linear issue (docs/linear.md).
OPTIONAL_LABELS = {"lead": "agent-lead", "plane": "agent-plane", "linear": "agent-linear",
                   # A ticket only a builder can do (it needs a workflow, or a file only a person opens): off the ghosts' queue.
                   "builder": "agent-builder",
                   # A lab ticket (orchestrator plan P2-7): its run goes to the shell set marked `lab_read`,
                   # which reads the lab (kubectl --context default, a narrow Vault read); without one it waits.
                   "lab": "lab"}
LIMIT_DEFAULTS = {
    "max_parallel_work": 2,
    "max_new_work_per_tick": 4,
    # Claude Code's `--max-turns` for a writer's run, only while every
    # `no_progress_*` below is 0; otherwise a writer (Claude Code or OpenCode)
    # has no turn limit and ends when it stops making progress.
    "max_turns": 150,
    # The tokens one writer's run may process (input, cache writes and reads,
    # output, over all its model calls), enforced by the engine, never told to
    # the model; past it the run ends. 0: no limit, the default
    # since the no-progress check (agentlib/progresswatch.py): a run that is
    # making progress is never ended by a count.
    "max_run_tokens": 0,
    # The no-progress check (agentlib/progresswatch.py): a writer's run is
    # ended only when, for this many minutes or model turns in a row, it
    # changed nothing in its checkout and got no tool result it had not had
    # before; or when it made the same tool call with the same input this
    # many times with neither in between. 0 turns each off.
    "no_progress_minutes": 20,
    "no_progress_turns": 30,
    "no_progress_repeats": 5,
    # What a cached input token counts for against `max_run_tokens`, 0 to 1
    #: about what plans and providers charge for a cached read,
    # so the limit measures fresh work. Codex (GPT), OpenCode (lab) and Claude
    # writer runs alike (a Claude run's cache reads; its cache writes count whole).
    "cached_input_weight": 0.1,
    "timeout_minutes": 90,
    "max_fix_attempts": 2,
    "max_review_rounds": 2,
    "max_reviews_per_ticket": 6,
    # The gate's reviews that asked for changes, over all of a ticket's attempts, before it goes to the
    # lead's moves (or a person) instead of more rounds (ticket 726, docs/how-it-works.md "Review rounds").
    "max_findings_rounds": 2,
    # Send-backs in a row that brought nothing new (the same commit again, or
    # the same findings again) before the ticket goes to the lead's moves
    # instead of more attempts (docs/how-it-works.md, "No progress goes to the lead").
    "max_no_progress_rounds": 2,
    "review_fix_rounds": 2,
    "max_changed_lines": 1000,
    # A change over max_changed_lines by at most this share of it still goes to
    # review, with a note saying so (ticket 1387: on 1 Dec 2026 a change of 1,004
    # lines against 1,000 stopped work and asked the owner). Small and stated.
    "size_tolerance_percent": 5,
    # A finished change of more lines than this is sent back without a review. 0: max_changed_lines and its tolerance;
    # `none`: never for its lines, so max_changed_lines is only what a ticket is planned at (max_diff_bytes still bounds
    # what a reviewer can read). docs/how-it-works.md, "A large change is reviewed first".
    "max_reviewed_lines": 0,
    "max_uncounted_lines": 20000,
    "max_unverified_lines": 3000,
    "no_checks_grace_minutes": 10,
    "account_cooldown_hours": 5,
    "review_tries": 3,
    "review_retry_minutes": 30,
    "max_diff_bytes": 400000,
    "schedule_max_turns": 60,
    # The same for a scheduled job's run on Claude.
    "schedule_max_tokens": 2000000,
    "schedule_timeout_minutes": 30,
    "schedule_tries_per_day": 2,
    "schedule_window_hours": 3,
    "clone_depth": 200,
    "max_artifact_megabytes": 1500,
    "max_push_megabytes": 50,
    "max_push_files": 2000,
    "tick_minutes": 10,
    # The shift doctor's `planner_stopped` (docs/shift-doctor.md):
    # the planner (a finished tick) or its wake-up job (a heartbeat that
    # succeeded) not seen for this many cycles of `tick_minutes` is a stop.
    "planner_stopped_cycles": 3,
    "plan_reserve": 1000,
    # The lead's parts of an item that names several repositories (docs/lead.md,
    # "Grooming the backlog"): items listed for it to split at once (the feed's
    # `for_parts`), items it splits in one pass (lead/splitting.py), and items
    # whose parts are filed in one tick.
    "lead_parts_asked": 10,
    "lead_parts_per_pass": 3,
    "lead_parts_per_tick": 5,
    # Intake proposals a company member filed that VECTOR accepts by code in
    # any 24 hours (docs/lead.md, "Intake proposals accepted by code"), also
    # never more in a tick than work slots are free. 0: none, a founder accepts each.
    "intake_accept_per_day": 0,
    # The writer's self-check before hand-in (agentlib/selfcheck.py): the
    # share of tickets, by a stable hash, whose writer is told the gate's four
    # most common reasons and whose tests are run with the code reverted
    # before the run ends. 0: off; 50: half, to compare the arms; 100: all.
    "selfcheck_percent": 0,
}
# The limits that may be a fraction; every other one is a whole number.
FLOAT_LIMITS = ("cached_input_weight",)
# Those that may say `none`: no limit at all.
NONE_LIMITS = ("max_reviewed_lines", "intake_accept_per_day")
NO_LIMIT = 10 ** 9
LIMIT_RANGES = {
    "max_parallel_work": (1, 40),
    "selfcheck_percent": (0, 100),
    "max_new_work_per_tick": (0, 50),
    "max_turns": (1, 1000),
    "max_run_tokens": (0, 500000000),
    "no_progress_minutes": (0, 350),
    "no_progress_turns": (0, 1000),
    "no_progress_repeats": (0, 100),
    "cached_input_weight": (0, 1),
    "timeout_minutes": (5, 350),
    "max_fix_attempts": (0, 20),
    "max_review_rounds": (1, 20),
    # The gate's reviews of one ticket over all its attempts, kept work and
    # re-labelling included; only a person's reset line starts it again
    # (docs/how-it-works.md, "Kept work and the review cap").
    "max_reviews_per_ticket": (1, 50),
    "max_findings_rounds": (1, 20),
    "max_no_progress_rounds": (1, 20),
    # Inside one work run: after the gate asks for changes, the author fixes
    # its own commits and the gate reviews again, at most this many times
    # (docs/how-it-works.md, "Fix rounds"). 0 turns them off.
    "review_fix_rounds": (0, 5),
    "max_changed_lines": (10, 1000000),
    "size_tolerance_percent": (0, 10),
    "max_reviewed_lines": (0, 1000000),
    # The ceilings of the files that do not count toward max_changed_lines
    # (projects.yml `uncounted`; docs/how-it-works.md, "Uncounted files"):
    # all of them, and those no generator check verified (a generated file
    # without a check, a lock file without one, golden files and snapshots).
    # Never unlimited.
    "max_uncounted_lines": (0, 200000),
    "max_unverified_lines": (0, 50000),
    "no_checks_grace_minutes": (0, 1440),
    "account_cooldown_hours": (0, 168),
    "review_tries": (1, 20),
    "review_retry_minutes": (0, 1440),
    "max_diff_bytes": (1000, 2000000),
    "schedule_max_turns": (1, 500),
    "schedule_max_tokens": (0, 500000000),
    "schedule_timeout_minutes": (5, 350),
    "schedule_tries_per_day": (1, 10),
    "schedule_window_hours": (1, 24),
    "clone_depth": (1, 100000),
    "max_artifact_megabytes": (1, 10000),
    "max_push_megabytes": (1, 2000),
    "max_push_files": (1, 100000),
    # The heartbeat's interval (scripts/heartbeat.py). Its job's time limit
    # in heartbeat.yml is above the largest value here.
    "tick_minutes": (2, 30),
    # At most 12 hours at 30 minutes a cycle: inside the day of runs the
    # doctor and the planner watch read.
    "planner_stopped_cycles": (2, 24),
    # The App installation's allowance kept for runs' publishes: a tick a
    # run woke plans only while what is left above it covers the scheduled
    # Plans before the reset, and a scheduled tick only while it is not
    # under it (agentlib/pace.py; docs/how-it-works.md, "The pace").
    "plan_reserve": (0, 20000),
    "lead_parts_asked": (1, 50),
    "lead_parts_per_pass": (1, 20),
    "lead_parts_per_tick": (1, 50),
    "intake_accept_per_day": (0, 200),
}
SECOND_REVIEWERS = ("", "claude", "gateway")
# `review.gpt_gate`: which model gates a GPT-written change first.
GPT_GATES = ("lab_first", "frontier_first")
GATED_MERGE = ("person", "two_approvals")   # `review.gated_merge`; the first is the default (agentlib/approvals.py MODES)
# Four since 2026-12-09: the ChatGPT plan's second model, the Copilot plan's
# two, then the lab's own, so a review still has a reviewer when both paid
# plans are at their limits (business.yml `review.gate_fallback_models`).
# Five since 2026-12-16: the paid Gemini API's Carbon before the lab's own
# (docs/gemini.md), taken out again while `gemini.on` is false.
MAX_GATE_FALLBACKS = 5
# `review.lab_reviews_at_once` when left out (planner `lab_gate_now`): 4 at once on the lab's model while it is the only gate with room.
LAB_REVIEWS_AT_ONCE = 4
# `review.second_models`: five, the paid Gemini API's Neon after the Copilot plan's (docs/gemini.md).
MAX_SECOND_MODELS = 5
# The paid Gemini API's cap (docs/gemini.md): the doctor's notice and the
# gateway's fallback, as shares of `gemini.monthly_cap_usd` in percent.
GEMINI_WARN_PCT = 75
GEMINI_FALLBACK_PCT = 90
# Globs as in agentlib/globs.py: `**` is any number of segments, `*` stays
# inside one, and a pattern with no slash is tried against every segment.
DEFAULT_HIGH_RISK = (
    "*auth*", "*session*", "*login*", "*oauth*", "*payment*", "*billing*", "*stripe*", "*migrations*", "*terraform*", "*Dockerfile*",
    "**/helm/**", "**/gitops/**", "**/ansible/**", ".github/**", ".forgejo/**", ".gitea/**",
    "**/permissions/**", "**/*acl*", "**/*.rules", "infra/**", "**/roles/**", "**/policies/**", "**/iam/**", "**/secrets/**",
    "**/*.tf", "**/k8s/**", "**/manifests/**",
    "deploy/**", "**/deploy*", "functions/**", "**/firebase.json", "**/cloudbuild*", "**/Dockerfile*", "**/compose*.y*ml", "**/charts/**",
)
MERGE_METHODS = ("squash", "merge", "rebase")
# Where a model job gets its Claude token: from the account broker in the lab
# (nothing stored at GitHub), or from the secret of its `agent-account-<n>`
# environment. The workflow files are written for one of the two;
# scripts/account_source.py rewrites them, and the tests hold them to this.
ACCOUNT_SOURCES = ("broker", "github-secrets")
_ACCOUNT_SIGN_IN_RE = re.compile(r"[a-z][a-z0-9-]{0,30}( [a-z0-9][a-z0-9-]{0,40}| --[a-z][a-z0-9-]{0,30}){1,8}")


class ConfigError(ValueError):
    pass


# What the tick tells a tracker about an item a ghost works on (docs/plane.md,
# docs/linear.md), and the state it moves the item to for each, unless
# business.yml says otherwise: a state's name, `group:<group>` (the first
# state of that group in the project or team), or "" (the state stays).
# Linear's state types are the same groups (its `canceled` is `cancelled`
# here, its `triage` is `backlog`).
# `shipping`: a ghost's change is merged and not live yet (docs/plane.md,
# "Shipping"): "" keeps the item where its pull request put it, never Done.
# `live`: it runs and its Done when holds (or cannot be checked): Done.
# `done` is no longer sent for a merge; it is kept so that a business.yml
# that names it still reads.
PLANE_EVENTS = TRACKER_EVENTS = {"working": "group:started", "review": "", "done": "group:completed", "needs": "", "closed": "", "shipping": "",
                                 "live": "group:completed"}
_PLANE_STATE_RE = re.compile(r"^(group:(backlog|unstarted|started|completed|cancelled)|[A-Za-z0-9][A-Za-z0-9 ._-]{0,49}|)$")
_PLANE_IDENT_RE = re.compile(r"^[A-Z0-9]{1,12}$")
_PLANE_WORKSPACE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_PLANE_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}$")
PLANE_WEB_RE = _PLANE_WEB_RE = re.compile(r"^https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?$")
PLANE_LIMITS = TRACKER_LIMITS = {"open_at_once": (4, (1, 50)), "per_tick": (2, (1, 30))}
# The ticket sources business.yml may name under `tickets`, what each calls
# the places that hold its items, and how its identifiers are described.
TRACKERS = {
    "plane": {"holds": "projects", "what": "project identifier", "whose": "Plane's, in capitals"},
    "linear": {"holds": "teams", "what": "team key", "whose": "Linear's, in capitals"},
}
# Where Linear's web app is when neither business.yml nor the broker says.
LINEAR_WEB = "https://linear.app"



# What ghosts may and may not change in the control repository lives in
# agentlib/controlpaths.py, a file on its own closed list (this one is only
# gated); re-exported here for the callers that read it from config.
from .controlpaths import CONTROL_CLOSED, CONTROL_GATED, control_closed, control_gated, persons_elsewhere  # noqa: E402,F401

@dataclass(frozen=True)
class PlaneProject:
    """One Plane project (or Linear team) whose ready items ghosts take: its
    identifier (`ACME`; a Linear team's key), the repository an item goes
    to when it names none with a `repo:<name>` label ("" for none), and the
    state for each event."""
    identifier: str
    default_repo: str = ""
    states: dict = field(default_factory=lambda: dict(PLANE_EVENTS))
    # Worked in order (docs/lead.md, "A project worked in order"): grooming
    # readies only its lowest-numbered open item, so when one merges the
    # next in the project's order is readied, and never two at once.
    pipeline: bool = False


@dataclass(frozen=True)
class PlaneTickets:
    """`tickets.plane` or `tickets.linear` in business.yml (docs/plane.md,
    docs/linear.md). `projects` are Plane's projects or Linear's teams."""
    workspace: str
    url: str
    ready_label: str
    projects: tuple
    open_at_once: int = 4
    per_tick: int = 2
    kind: str = "plane"
    # Linear only: the project whose documents a `tracker-read` snapshot
    # lists (the meetings' project, by name); "" for none.
    documents: str = ""
    # Where items the system creates go (docs/tickets.md, "Creating items"):
    # one of `projects`, by its identifier; "" for the first.
    file_project: str = ""
    # Plane only (docs/plane.md, "Ghosts in Plane"): each ghost's own
    # account, by roster id (and `ghosts`, the shared any-ghost account) ->
    # its address in Plane. Empty: no ghost has an account the tick knows,
    # and only the ready label hands work over.
    ghosts: dict = field(default_factory=dict)
    # Plane only: where a ghost's proposal goes (docs/tickets.md, "Tickets
    # from the ghosts"): `items` (a work item in `file_project`) or `intake`
    # (`file_project`'s intake, as the ghost that filed it).
    proposals: str = "items"
    # Plane only: what becomes of a proposal's intake copy when triage moves
    # it out of the intake (docs/lead.md, "A lane checked again"): `keep`
    # (the default: it stays, labelled `moved`, naming the item it became, so
    # every link to its number still leads there) or `remove` (its creator
    # removes it; Plane then has no page at the old number).
    moved_from_intake: str = "keep"
    # Plane only: whether the heartbeat asks the account broker for Plane's
    # doorbell while it sleeps (docs/plane.md, "The early tick"). Needs the
    # lab to let the heartbeat's pod reach the broker's main port.
    early_tick: bool = False
    # Plane only (docs/plane.md, "Starting from the item", P4b 3c-3): a
    # ready item starts a work run of its own, with its subject and no
    # GitHub issue copy, when the broker can read one item by its reference
    # (`POST /v1/plane/item`); else the copy is filed as before. Off unless on.
    direct: bool = False
    # Plane only (P4b 3c-5): the pull request of an item started from itself
    # (`agent/<REF>`) merges by the same gates as an issue's (green checks, a
    # low-risk approval of its head by its subject, the base and writer
    # rules, the merge rule); off, a person merges it. Only with `direct`.
    direct_merge: bool = False
    # Linear only: the labels, by name, that make an issue a question for
    # the founders (docs/lead.md, "Questions for the founders"): `founder`
    # (a decision; taken off on a founder's go), `money` (the owner's alone,
    # no choice that spends) and `activation` (merged, waiting on a manual
    # switch: a yes or no, recorded, never switched by the system).
    founder_labels: tuple = ("needs-founder",)
    money_labels: tuple = ("money-alert",)
    activation_labels: tuple = ("activation-gated",)

    @property
    def create_project(self) -> str:
        return self.file_project or self.projects[0].identifier

    def project(self, identifier: str) -> PlaneProject | None:
        return next((p for p in self.projects if p.identifier == identifier), None)

    def item_url(self, ref: str, web: str = "") -> str:
        """The address of an item (`ACME-12`) in the tracker's web app:
        under `url`, else under `web` (what the broker said), else '' (for
        Linear, else under linear.app)."""
        if self.kind == "linear":
            return f"{self.url or web or LINEAR_WEB}/{self.workspace}/issue/{ref}"
        base = self.url or web
        return f"{base}/{self.workspace}/browse/{ref}/" if base else ""


TrackerProject, TrackerTickets = PlaneProject, PlaneTickets

# The shared account every ghost may act as, besides each ghost's own.
SHARED_GHOST = "ghosts"
# A ghost account's address in the tracker (Plane's members API names a
# member by it; the lab's bots have addresses at the reserved name
# bots.invalid, which no mailbox can have).
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,190}$")
PROPOSALS = ("items", "intake")
MOVED_FROM_INTAKE = ("keep", "remove")
MAX_GHOST_ACCOUNTS = 64

# business.yml `github_tick`.
TICK_COUNTS, TICK_ASKS = "counts", "asks"


def lists_digest(*lists) -> str:
    """The fingerprint of the configured reviewers, in their order."""
    return hashlib.sha256(json.dumps(lists, ensure_ascii=True).encode()).hexdigest()[:12]


def _ghost_accounts(data, where_: str, roster) -> dict:
    """`tickets.plane.ghosts`: {roster id or `ghosts`: account address}.
    Every id must be one of the public identity index's (`roster`, when the
    index could be read), and no address may be two ghosts'."""
    if data is None:
        return {}
    if not isinstance(data, dict) or len(data) > MAX_GHOST_ACCOUNTS:
        raise ConfigError(f"`{where_}.ghosts` must map up to {MAX_GHOST_ACCOUNTS} ghosts (by roster id, and `{SHARED_GHOST}`) to their accounts")
    out, seen = {}, {}
    for ghost_id, address in data.items():
        if not GHOST_ID_RE.match(str(ghost_id)):
            raise ConfigError(f"`{where_}.ghosts.{ghost_id}` is not a ghost's roster id")
        if ghost_id != SHARED_GHOST and roster is not None and ghost_id not in roster:
            raise ConfigError(f"`{where_}.ghosts.{ghost_id}` is not a ghost of the cast (ghosts/cast.json)")
        _match(address, _ACCOUNT_RE, f"`{where_}.ghosts.{ghost_id}` (the account's address in Plane)")
        if address.casefold() in seen:
            raise ConfigError(f"`{where_}.ghosts`: `{seen[address.casefold()]}` and `{ghost_id}` have the same account")
        seen[address.casefold()] = ghost_id
        out[ghost_id] = address
    return out


_PERSON_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


def _people(data) -> dict:
    """`people` in business.yml: {<GitHub login>: {plane: <display name>,
    linear: <display name>}}, each tracker's name optional. Names, never ids."""
    if data is None:
        return {}
    if not isinstance(data, dict) or len(data) > 50:
        raise ConfigError("`people` must be a mapping of up to 50 GitHub logins to their names in the trackers")
    out = {}
    for login, names in data.items():
        _match(login, re.compile(r"^[A-Za-z0-9-]{1,39}$"), f"the GitHub login `{login}` in `people`")
        if not isinstance(names, dict) or not names:
            raise ConfigError(f"`people.{login}` must map a tracker (plane, linear) to the person's display name there")
        _unknown(names, (*TRACKERS, "role"), f"people.{login}")
        if "role" in names and names["role"] not in ROLES:
            raise ConfigError(f"`people.{login}.role` must be one of {', '.join(ROLES)}")
        out[login] = {kind: (name if kind == "role" else _match(name, _PERSON_NAME_RE, f"`people.{login}.{kind}` (a display name)"))
                      for kind, name in names.items()}
    if sum(1 for names in out.values() if names.get("role") == "coordinator") > 1:
        raise ConfigError("`people`: at most one person has `role: coordinator`")
    return out


# A person's role in business.yml `people` (docs/sessions.md, "Choices"):
# `coordinator`, who takes a ticket an owner hands off from a card.
ROLES = ("coordinator",)


# Linear's labels for the founders' questions (docs/lead.md, "Questions for
# the founders"), each a list in business.yml, with its default. `blocked`
# is not among them by default (a third party may be what blocks), but a
# company may list it in `founder_labels`.
FOUNDER_LABEL_KEYS = {"founder_labels": ("needs-founder",), "money_labels": ("money-alert",), "activation_labels": ("activation-gated",)}


def _tracker(data, kind: str = "plane", roster=None, slots: int = 0) -> PlaneTickets | None:
    """`tickets.<kind>`, or None when it is absent: then nothing about that
    tracker happens anywhere. `slots`: `limits.max_parallel_work`, for
    `open_at_once: slots` (twice the work slots, so one waits behind each)."""
    if data is None:
        return None
    where_ = f"tickets.{kind}"
    holds, what, whose = TRACKERS[kind]["holds"], TRACKERS[kind]["what"], TRACKERS[kind]["whose"]
    if not isinstance(data, dict):
        raise ConfigError(f"`{where_}` must be a mapping")
    _unknown(data, ("workspace", "url", "ready_label", holds, "file_project", *PLANE_LIMITS,
                    *(("documents", *FOUNDER_LABEL_KEYS) if kind == "linear" else ("ghosts", "proposals", "early_tick", "moved_from_intake", "direct", "direct_merge"))), where_)
    workspace = _match(_need(data, "workspace", str, f"{where_}."), _PLANE_WORKSPACE_RE, f"`{where_}.workspace`")
    # Where people open the tracker, for links. Optional: the account
    # broker's configuration in the lab says it too, and is asked when this
    # is empty (a lab host name does not belong in this repository).
    url = data.get("url", "")
    if url != "":
        _match(url, _PLANE_WEB_RE, f"`{where_}.url` (https://host, no path)")
    label = _match(data.get("ready_label", "ghost-ready"), _PLANE_LABEL_RE, f"`{where_}.ready_label`")
    if label.lower().startswith("repo:"):
        raise ConfigError(f"`{where_}.ready_label` cannot start with `repo:`: those labels name the repository")
    limits = {}
    for key, (default, (low, high)) in PLANE_LIMITS.items():
        if key == "open_at_once" and data.get(key) == "slots" and slots > 0:
            limits[key] = 2 * slots
            continue
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ConfigError(f"`{where_}.{key}` must be a number from {low} to {high}")
        limits[key] = value
    projects_in = _need(data, holds, dict, f"{where_}.")
    if not 1 <= len(projects_in) <= 10:
        raise ConfigError(f"`{where_}.{holds}` must name 1 to 10 {holds}")
    projects = []
    for identifier, entry in projects_in.items():
        where = f"{where_}.{holds}.{identifier}"
        _match(identifier, _PLANE_IDENT_RE, f"the {what} `{identifier}` ({whose})")
        entry = {} if entry is None else entry
        if not isinstance(entry, dict):
            raise ConfigError(f"`{where}` must be a mapping")
        _unknown(entry, ("default_repo", "states", "pipeline"), where)
        pipeline = entry.get("pipeline", False)
        if not isinstance(pipeline, bool):
            raise ConfigError(f"`{where}.pipeline` must be true or false")
        default_repo = entry.get("default_repo", "")
        if default_repo != "":
            _match(default_repo, NAME_RE, f"`{where}.default_repo`")
        states_in = entry.get("states", {})
        if not isinstance(states_in, dict):
            raise ConfigError(f"`{where}.states` must be a mapping")
        _unknown(states_in, PLANE_EVENTS, f"{where}.states")
        states = dict(PLANE_EVENTS)
        for event, value in states_in.items():
            states[event] = _match(value, _PLANE_STATE_RE, f"`{where}.states.{event}` (a state's name, group:<group>, or empty)")
        projects.append(PlaneProject(identifier=identifier, default_repo=default_repo, states=states, pipeline=pipeline))
    documents = data.get("documents", "")
    if documents != "" and (not isinstance(documents, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:-]{0,79}", documents)):
        raise ConfigError(f"`{where_}.documents` must be a Linear project's name")
    file_project = data.get("file_project", "")
    if file_project != "" and file_project not in [p.identifier for p in projects]:
        raise ConfigError(f"`{where_}.file_project` must be one of `{where_}.{holds}`")
    ghosts = _ghost_accounts(data.get("ghosts"), where_, roster)
    proposals = data.get("proposals", "items")
    if proposals not in PROPOSALS:
        raise ConfigError(f"`{where_}.proposals` must be one of {', '.join(PROPOSALS)}")
    moved = data.get("moved_from_intake", "keep")
    if moved not in MOVED_FROM_INTAKE:
        raise ConfigError(f"`{where_}.moved_from_intake` must be one of {', '.join(MOVED_FROM_INTAKE)}")
    early_tick = data.get("early_tick", False)
    if not isinstance(early_tick, bool):
        raise ConfigError(f"`{where_}.early_tick` must be true or false")
    direct = data.get("direct", False)
    if not isinstance(direct, bool):
        raise ConfigError(f"`{where_}.direct` must be true or false")
    direct_merge = data.get("direct_merge", False)
    if not isinstance(direct_merge, bool):
        raise ConfigError(f"`{where_}.direct_merge` must be true or false")
    if direct_merge and not direct:
        raise ConfigError(f"`{where_}.direct_merge` merges what `direct` starts: it needs `direct: true`")
    founder = {}
    for key, default in FOUNDER_LABEL_KEYS.items():
        names = data.get(key, list(default))
        if not isinstance(names, list) or len(names) > 10:
            raise ConfigError(f"`{where_}.{key}` must be a list of at most 10 label names")
        founder[key] = tuple(_match(name, _PLANE_LABEL_RE, f"`{where_}.{key}` (a label's name)") for name in names)
    return PlaneTickets(workspace=workspace, url=url, ready_label=label, projects=tuple(projects), kind=kind, documents=documents, file_project=file_project,
                        ghosts=ghosts, proposals=proposals, early_tick=early_tick, direct=direct, direct_merge=direct_merge, moved_from_intake=moved, **limits, **founder)


def _plane(data) -> PlaneTickets | None:
    return _tracker(data, "plane")


@dataclass(frozen=True)
class Lane:
    """One kind of work (`writers.lanes.<name>`): which tickets are it (a
    label, a whole word or phrase of the title, a path its `agent-may-edit:`
    lines name) and the writer families that suit it, best first. `share`:
    when Claude and GPT both are in the chain, the company's share
    (`writers.weights`) orders them per ticket instead of the list."""
    name: str
    families: tuple
    labels: tuple = ()
    words: tuple = ()
    paths: tuple = ()
    share: bool = False


@dataclass(frozen=True)
class Specialist:
    """One ghost's writers (`writers.specialists.<ghost>`): the families that
    suit its job, best first, and for each the model and effort its runs get
    (`claude: opus@xhigh`). A ticket's own `model:` and `effort:` labels still
    win, and so do a lore ticket, a fix round and a second try."""
    ghost: str
    families: tuple
    models: dict = field(default_factory=dict)      # family -> model
    efforts: dict = field(default_factory=dict)     # family -> effort


LANE_FAMILIES = ("claude", "gpt", "lab")
_LANE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,14}$")


def parse_lanes(raw, work_gpt_model: str, work_local_model: str) -> tuple:
    """`writers.lanes`, strictly: a mapping of lane name to {families,
    labels, words, paths, share}, at most 12 lanes. A family the business
    cannot write with (GPT without `work_gpt`, the lab without `work_local`)
    is refused, so a lane never names a writer that could not start."""
    if raw is None:
        return ()
    if not isinstance(raw, dict) or len(raw) > 12:
        raise ConfigError("`writers.lanes` is a mapping of at most 12 lanes: name -> {families, labels, words, paths, share}")
    out = []
    for name, lane in raw.items():
        where = f"writers.lanes.{name}"
        if not isinstance(name, str) or not _LANE_NAME_RE.match(name):
            raise ConfigError(f"`{where}`: a lane's name is lower case, at most 15 characters")
        if not isinstance(lane, dict):
            raise ConfigError(f"`{where}` must be a mapping")
        _unknown(lane, ("families", "labels", "words", "paths", "share"), where)
        families = lane.get("families")
        if not isinstance(families, list) or not families or len(set(families)) != len(families) or any(f not in LANE_FAMILIES for f in families):
            raise ConfigError(f"`{where}.families` lists writer families, best first, each once: {', '.join(LANE_FAMILIES)}")
        if "gpt" in families and not work_gpt_model:
            raise ConfigError(f"`{where}.families` names gpt, but this business has no `work_gpt`")
        if "lab" in families and not work_local_model:
            raise ConfigError(f"`{where}.families` names lab, but this business has no `work_local`")
        lists = {}
        for key, pattern in (("labels", r"^[A-Za-z0-9][A-Za-z0-9:._ /-]{0,49}$"), ("words", r"^[a-z0-9][a-z0-9 ._-]{0,39}$"),
                             ("paths", r"^[A-Za-z0-9_.*/-][A-Za-z0-9_.*/{},-]{0,119}$")):
            values = lane.get(key, []) or []
            if not isinstance(values, list) or len(values) > 40 or any(not isinstance(v, str) or not re.match(pattern, v.strip()) for v in values):
                raise ConfigError(f"`{where}.{key}` must be a list of at most 40 short entries")
            lists[key] = tuple(v.strip().lower() if key != "paths" else v.strip() for v in values)
        if not any(lists.values()):
            raise ConfigError(f"`{where}` needs labels, words or paths: what makes a ticket this kind of work")
        share = lane.get("share", False)
        if not isinstance(share, bool):
            raise ConfigError(f"`{where}.share` must be true or false")
        out.append(Lane(name, tuple(families), lists["labels"], lists["words"], lists["paths"], share))
    return tuple(out)


_SPECIALIST_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")


def parse_specialists(raw, agent_model: str, work_gpt_model: str, work_gpt_fallbacks: tuple, work_gpt_codex: bool) -> dict:
    """`writers.specialists`, strictly: ghost id -> {families, claude, gpt},
    at most 40. A model must be one a ticket's label could name for that
    family (agentlib/writerpick.py) and an effort one that family takes, so
    the table can never start a run the workflow would refuse."""
    from . import routingrules
    choice = routingrules.RULES["writer_choice"]
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 40:
        raise ConfigError("`writers.specialists` is a mapping of at most 40 ghosts: id -> {families, claude, gpt}")
    allowed = {"claude": ({*choice["claude_models"], *([agent_model] if agent_model else [])}, set(choice["claude_efforts"])),
               "gpt": ({m for m in (work_gpt_model, *work_gpt_fallbacks) if m}, set(choice["codex_efforts"]) if work_gpt_codex else set())}
    out = {}
    for ghost, entry in raw.items():
        where = f"writers.specialists.{ghost}"
        if not isinstance(ghost, str) or not _SPECIALIST_RE.match(ghost):
            raise ConfigError(f"`{where}`: a ghost's id, as ghosts/cast.json has it")
        if not isinstance(entry, dict):
            raise ConfigError(f"`{where}` must be a mapping")
        _unknown(entry, ("families", "claude", "gpt"), where)
        families = entry.get("families")
        if not isinstance(families, list) or not families or len(set(families)) != len(families) or any(f not in ("claude", "gpt") for f in families):
            raise ConfigError(f"`{where}.families` lists claude and gpt, best first, each once")
        if "gpt" in families and not work_gpt_model:
            raise ConfigError(f"`{where}.families` names gpt, but this business has no `work_gpt`")
        models, efforts = {}, {}
        for family in ("claude", "gpt"):
            said = entry.get(family, "")
            if not said:
                continue
            if family not in families or not isinstance(said, str):
                raise ConfigError(f"`{where}.{family}` is `<model>@<effort>` for a family of its `families`")
            model, _, effort = said.partition("@")
            if model not in allowed[family][0]:
                raise ConfigError(f"`{where}.{family}`: {model!r} is not a model a writer may be given ({', '.join(sorted(allowed[family][0]))})")
            if effort and effort not in allowed[family][1]:
                raise ConfigError(f"`{where}.{family}`: {effort!r} is not an effort its harness takes ({', '.join(sorted(allowed[family][1]))})")
            models[family], efforts[family] = model, effort
        out[ghost] = Specialist(ghost, tuple(families), models, efforts)
    return out


@dataclass(frozen=True)
class ShellSet:
    """One of the shell pool's sets (business.yml `runners.shells`): its own
    runner label, the architecture of its machine and how many runners it
    holds at once (the lab's maxRunners for it). docs/how-it-works.md,
    "Which shell set"."""
    label: str
    arch: str
    runners: int
    # Its runners read the lab (orchestrator plan P2-7; docs/how-it-works.md,
    # "Lab tickets run as ghosts"): kubectl's `view` with `--context default`
    # and a narrow Vault read. Only a ticket labelled `lab` goes there, and
    # such a ticket goes nowhere else.
    lab_read: bool = False
    # The sandbox sizes (projects.yml `sandbox`) whose runs it may take: more
    # than one where the lab's sets give a run the same machine.
    sizes: tuple = ("standard",)
    # The sandboxes the lab holds for it, where `runners` counts something
    # else (business.yml, the arm64 set); None: `runners`.
    places: int | None = None

    @property
    def holds(self) -> int:
        """How many of its runs have a sandbox at once, as far as business.yml says."""
        return self.runners if self.places is None else self.places


# business.yml `own_names` and `figures` (docs/lead.md).
MAX_OWN_NAMES = 100
_OWN_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&'+-]{0,59}")
MAX_FIGURES = 12
_FIGURE_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9 -]{0,29}")
# A figure's `label`: how a question names it, word for word.
_FIGURE_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ,.;:()&'%/+-]{0,159}")

SHELL_ARCHES = ("amd64", "arm64")
MAX_SHELL_RUNNERS = 64


@dataclass(frozen=True)
class Config:
    business: str
    org: str
    control_repo: str
    bot_login: str
    allowed_actors: tuple[str, ...]
    lane: str
    public_runner: str
    exclude_repos: tuple[str, ...]
    skip_archived: bool
    skip_forks: bool
    labels: dict = field(default_factory=dict)
    limits: dict = field(default_factory=dict)
    include_public: bool = False
    # `scope.open_web` (docs/security.md, "The open web"): writers' runs ask
    # the broker for it. It opens nothing by itself: the broker's and the
    # proxy's own switches must be on too. "trial": runs on the trial
    # repositories (below) alone.
    open_web: bool | str = False
    # `scope.company_reads` (docs/security.md, "The company's other
    # repositories"): writers' runs read them, each as far as
    # agentlib/companyreads.py says. "trial": runs on the trial
    # repositories (below) alone.
    company_reads: bool | str = False
    # The shell pool's sets, each by its own label (business.yml
    # `runners.shells`), in the order listed: the planner sends a model job
    # to the one with the most free room. Empty: one label for the pool, as
    # the repository variables say (AGENT_SHELL and its -any and size labels).
    shell_sets: tuple = ()
    # The control repository (docs/security.md, "What ghosts never change"):
    # `closed` (the default) keeps every ghost out of it; `gated` lets ghosts
    # build there and open pull requests; the engine merges a ghost's approved
    # change there, one that touches a closed or gated path only on two
    # approvals, and a person merges what decides who may approve
    # (controlpaths.merge_refused).
    control_repo_mode: str = "closed"
    # Trial repositories (`scope.trial_repos`, docs/how-it-works.md, "Trial
    # repositories"): out of every job as an excluded one is, except a
    # ticket's own run (the planner's start, work.py, review.py), and there
    # only for a ticket a person labelled `model:<family>`.
    trial_repos: tuple[str, ...] = ()
    # How long a trial ticket stands behind the business's own work after its
    # start label (`scope.trial_wait_minutes`); after that it takes its place
    # by its label's time like any other ticket.
    trial_wait_minutes: int = 45
    # Who else may start a ticket on a trial repository (`scope.trial_starters`): their start label counts
    # there, and only on a ticket that also carries a `trial:` label. Never anywhere else, never the bot.
    trial_starters: tuple[str, ...] = ()
    # The runs that start on the lab's forge instead of GitHub (`forge_runs`, agentlib/forgestarts.py): for each
    # repository named, the kinds that do (work, review, schedule). A kind left out of a named repository waits.
    # A scheduled job is the control repository's, and stays at GitHub until listed or the tick itself moves. None named: every run is GitHub's.
    # docs/how-it-works.md, "Runs on the lab's forge".
    forge_runs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # `scope.ghost_trials` (docs/schedules.md, "A trial a ghost asks for"):
    # a run may ask for a prompt or a model to be tried on the replay suite.
    # "trial": runs on the trial repositories alone.
    ghost_trials: bool | str = False
    review_gateway_url: str = ""
    review_prefilter_model: str = ""
    # `review.first_pass_model`: the lab's model reads a change
    # before the gate and may send it back for obvious breakage, never
    # approve it. Empty: no first pass.
    review_first_pass_model: str = ""
    review_gate_model: str = ""
    review_gate_fallback_models: tuple[str, ...] = ()
    # `review.gpt_gate` (2026-12-16, "Which model for which job"): which
    # model gates a change GPT wrote. `lab_first`: the lab's prefilter model
    # first, then the gate models of another family (the rule until
    # 2026-12-16). `frontier_first`: the gate models of another family first
    # (Gemini, Claude), the prefilter model last, like any other writer.
    review_gpt_gate: str = "lab_first"
    # `review.gpt_gate_daily` (2026-12-16): a gateway route with a daily
    # budget of its own that gates GPT's ordinary changes. Past the day's
    # budget the lab's model reads them first and the Claude review on our own
    # accounts decides; a change on a high-risk path keeps `frontier_first`'s
    # order. Not read under `lab_first`, so that stays a one-word way back. Empty: every GPT change has that order.
    review_gpt_gate_daily: str = ""
    # `review.second_not_writer` (2026-12-16): the second seat never asks a
    # model of the writer's own family (scripts/review.py
    # `second_without_writer`). Off: as before, only the gate's family rule.
    review_second_not_writer: bool = False
    # `review.lab_reviews_at_once` (2026-12-23): while the lab's model is the only gate reviewer with room, at most
    # this many review runs at once (planner `lab_gate_now`): the machine gives most at 4 to 10 requests at once, and
    # past 10 every request slows until reviews time out. Left out: 4; 0: no cap.
    review_lab_at_once: int = 4
    # `review.lab_thinking_budget` (2026-12-23): the most thinking tokens the lab's own model may spend on a gate answer;
    # past it vLLM ends the thinking and the answer follows (`thinking_token_budget`, which only its Chat Completions
    # endpoint takes: scripts/review.py then asks there). 0, the default: no budget, the Responses API as before. Off
    # until the planted-defects comparison of 4,000 and 8,000 against none is in.
    review_lab_thinking_budget: int = 0
    # `review.gated_merge` (2026-12-21): who merges a change to a gated path of
    # the control repository: `person`, or `two_approvals`, the engine once two
    # model families other than the writer's approved exactly its head
    # (agentlib/approvals.py).
    review_gated_merge: str = "person"
    # `review.person_merges` (2026-12-24): the files of other repositories that
    # decide who may approve, which a person merges (`person_files`). The
    # control repository's own list is controlpaths.DECIDES.
    review_person_merges: dict = field(default_factory=dict)
    review_model_families: dict = field(default_factory=dict)
    # The design judge (agentlib/visionjudge.py): a multimodal model that
    # scores a visual ticket's renders. Default: the gate model. `api` is the
    # gateway route it is asked on (`responses` for the frontier models,
    # `chat` for an OpenAI-compatible chat model such as a lab vision model);
    # `family` names its model family when its name does not say it.
    review_vision_model: str = ""
    review_vision_api: str = "responses"
    review_vision_family: str = ""
    # Further design judges, in order: each asked only when the one
    # before cannot serve, and only one of another family than the author's.
    review_vision_fallback_models: tuple[str, ...] = ()
    review_second: str = ""
    review_second_models: tuple[str, ...] = ()
    # The fingerprint of all the reviewers named here, as the file has them (`lists_digest`, for agentlib/spentplans.py):
    # a review held for spent plans is asked for again when it changes.
    review_lists: str = ""
    # `review.trial_models`: models asked the day's planted changes beside the two seats, deciding nothing (agentlib/modeltrial.py).
    review_trial_models: tuple[str, ...] = ()
    # `review.plan_second_model`: a model of another family than the plan reviewer, asked about each reviewed plan once,
    # changing nothing (agentlib/planwatch.py). Empty: nobody is asked.
    review_plan_second_model: str = ""
    high_risk_paths: tuple[str, ...] = ()
    # `review.second_skips_docs_and_new_tests` (agentlib/highrisk.py): a
    # document or a new test file is not high-risk by its path's name, and
    # text that steers ghosts or the system always is.
    review_second_skips_plain: bool = False
    # `review.one_review_first` (agentlib/onereview.py): while no second seat
    # can answer, tickets one review lands start before the rest. On unless
    # business.yml says `false`.
    review_one_review_first: bool = True
    agent_model: str = ""
    schedule_model: str = ""
    # `work_gpt.model` (docs/how-it-works.md, "Which model writes"): the model
    # a ghost's run on GPT asks through the lab's gateway (review.gateway_url)
    # with Codex. Empty: no run is on GPT.
    work_gpt_model: str = ""
    work_gpt_fallback_models: tuple[str, ...] = ()
    # `work_gpt.merge`: `after_claude` (a GPT change waits for a Claude review
    # before it merges), `after_review` (the configured second reviewer),
    # or `on_gate` (the lab's gate decides ordinary paths).
    work_gpt_merge: str = "after_claude"
    # `work_gpt.claude_wait_minutes` (agentlib/claudewait.py): under
    # `after_claude`, how long a change waits for a Claude account with room
    # before the gateway's Claude route reviews it instead. 0: it waits.
    work_gpt_claude_wait_minutes: int = 0
    work_gpt_harness: str = "codex"
    # `work_gpt.claude_for`: a ticket with one of these labels, or one of these
    # words in its title, is written by Claude unless a person labels it
    # `model:gpt` (lore, canon and art by default).
    work_gpt_claude_labels: tuple = ("lore", "canon", "art")
    work_gpt_claude_words: tuple = ("lore", "canon", "art")
    # `work_local`: a ghost's run on the lab's own model through OpenCode (the
    # `lab` family). Empty model: none. Its second reviewer is selected by merge.
    work_local_model: str = ""
    work_local_merge: str = "after_claude"
    work_local_context_tokens: int = 131072
    work_local_layer: str = "none"
    # `work_local.loop_guard` (GS-886): what the layer's loop guard does at a
    # confirmed loop in this business's lab runs: stop_first (the default:
    # end the run there), redirect (a change-of-approach note first), or off.
    work_local_loop_guard: str = "stop_first"
    # `work_local.max_running`: how many lab-written runs may be in flight at
    # once (a start count, never a rate or CPU cap); 0: only max_parallel_work.
    work_local_max_running: int = 0
    # `work_local.when_plans_out`: when no Claude account and no
    # GPT plan has room, a ticket the lab may write starts on the lab's model
    # instead of waiting. Off unless the mapping is there. Never a ticket with
    # one of `skip_labels`, of one of `skip_lanes`, or naming a high-risk path.
    work_local_when_out: bool = False
    work_local_out_skip_labels: tuple = ()
    work_local_out_skip_lanes: tuple = ()
    # `trial_routes`: routes (agentlib/labroute.py, `code.s`) the lab may then try a few times before its record decides. None by default.
    work_local_out_trial_routes: tuple = ()
    # `work_scout.model`: a gateway model that writes a new
    # attempt's "Where to start" brief before the writer begins
    # (agentlib/scout.py). Empty: no scout, the writer explores as before.
    work_scout_model: str = ""
    # `work_local.quick_first`: the quick lane on the lab first,
    # under a hard turn and time limit, handed to a frontier writer on a miss;
    # {max_turns, max_minutes, trial_tickets, keep_within_pct}, or None (off).
    work_local_quick_first: dict | None = None
    # `writers` (docs/how-it-works.md, "Which model writes"): how new
    # tickets with no writer of their own are shared between the families,
    # and when an account or a family takes no new start.
    #   weights        claude and gpt shares for such tickets (gpt 0: GPT
    #                  writes only when no Claude account has room, as before)
    #   account_*_pct  a Claude account takes no new attempt once its five-hour
    #                  window or its week is at or past this share (the rest
    #                  is kept for fix rounds of attempts already on it); with
    #                  every account past them, GPT writes
    #   second_try     `other_family`: a ticket whose attempt failed (not for an
    #                  outside reason) gets its next attempt on the other family,
    #                  once; `important`: only a ticket labelled `important`, on
    #                  GPT (the rule before 2026-12-02)
    #   schedules_on_claude  false: a `model: frontier` scheduled job runs on the
    #                  gateway's model and leaves the Claude accounts to writing
    writers_weights: dict = field(default_factory=lambda: {"claude": 1, "gpt": 0})
    writers_account_five_hour_pct: int = 80
    writers_account_week_pct: int = 85
    # New attempts stop when an account's week is past the part of the week
    # gone plus this margin; 100 turns the pace line off.
    writers_account_pace_margin_pct: int = 5
    # `writers.gpt_reserve_pct`: the share of the ChatGPT plan's week kept
    # for the review's gate and the Lead (planner `gpt_reserve`), shrinking
    # with the week towards its reset. Past it nothing else starts on the
    # plan: it writes on another model with room, or waits. 0: no reserve.
    writers_gpt_reserve_pct: int = 0
    writers_second_try: str = "other_family"
    writers_schedules_on_claude: bool = True
    # `fix_rounds.choose_from_tests` (ticket 1553; docs/how-it-works.md, "Pull
    # requests"): a pull request with red checks gets a fix round, a cheap
    # retry or the other family by what the failing checks said
    # (agentlib/nextstep.py). Off: the fixed rule, fix rounds then a restart.
    fix_rounds_choose_from_tests: bool = False
    # `fix_rounds.while_findings_shrink`: the caps on starts, rounds and reviews
    # of one ticket count from its latest new low in findings (reviewcap.progress_since).
    fix_rounds_while_findings_shrink: bool = False
    # `writers.lanes` (docs/how-it-works.md, "Which model writes"):
    # each kind of work and the writers that suit it, in order. A tuple of
    # Lane, in the file's order; a ticket takes the first lane it matches.
    writers_lanes: tuple = ()
    # `writers.specialists`: each ghost's own writers (`Specialist`), by its id.
    writers_specialists: dict = field(default_factory=dict)
    # Outside lanes: a founder's own agents take a ticket by its label or assignee (agentlib/outsidelane.py).
    writers_outside: tuple = ()
    # `environment` (agentlib/envfit.py): what the lab's shell
    # lacks today (a ticket that needs one of these never starts there), and
    # when the lab last changed the shell (an agent's stop on its machine
    # before that no longer holds a ticket off it).
    #   lacks          github_downloads, network, gpu, device, tool, memory
    #                  (default: github_downloads, gpu, device)
    #   fixed_since    a time; empty: never
    environment_lacks: tuple = envfit.DEFAULT_LACKS
    environment_fixed_since: object = None
    # `forge_schedules` (docs/schedules.md, "Held on the lab forge"): the jobs
    # a tick on the lab forge may start. The others are held there.
    forge_schedules: tuple[str, ...] = ()
    # forge-trials.yml beside business.yml (docs/schedules.md, "A job tried on
    # the lab forge"): the jobs GitHub's tick starts on the forge. The others start at GitHub.
    forge_trials: tuple[str, ...] = ()
    # `schedule_local` (docs/schedules.md, "Which model"): the lab model a
    # `model: local` job asks through the gateway (review.gateway_url), and
    # the search service its `web` tool uses. Empty: no job runs local.
    schedule_local_model: str = ""
    schedule_search_url: str = ""
    # `schedule_local.structure_model` (docs/schedules.md, "Structuring a
    # local job's proposals"): the frontier model, through the same gateway,
    # that turns a local job's suggestions into its proposals block when the
    # local model left it out. Empty: off for this business.
    schedule_structure_model: str = ""
    # `schedule_local.gateway_model` (docs/schedules.md, "Which model"): the
    # gateway's stronger model a `model: gateway` job asks, falling back to
    # `schedule_local.model` when it cannot be reached. Empty: no such jobs.
    schedule_gateway_model: str = ""
    # `schedule_local.gateway_fallback_models` (docs/schedules.md, "Claude,
    # in order"): tried in order when `gateway_model` cannot answer, before
    # the lab's own model. At most two.
    schedule_gateway_fallback_models: tuple[str, ...] = ()
    # `copilot` (docs/copilot.md): the owner's Copilot plan through the
    # gateway. `on` is the one switch: off, every `copilot-` model is taken
    # out of every list here, so nothing asks one. `plan_credits`: the
    # plan's monthly allowance; `engine_monthly_credits`: the owner's own
    # optional line for the engine's use (0: none set).
    copilot_on: bool = False
    # `gemini` (docs/gemini.md): Google's Gemini API on the business's own
    # Google Cloud project, paid tier, through the gateway. `on` is the one
    # switch: off, every paid Gemini route is taken out of every list here.
    # `monthly_cap_usd`: the owner's hard cap; the doctor raises a notice at
    # `warn_pct` and at `fallback_pct` of it, where the gateway stops asking.
    gemini_on: bool = False
    gemini_monthly_cap_usd: float = 0.0
    gemini_warn_pct: int = GEMINI_WARN_PCT
    gemini_fallback_pct: int = GEMINI_FALLBACK_PCT
    # The lab's trace store's collector (ticket 638, agentlib/traces.py): OTLP
    # over HTTP, in-cluster. '' (no `traces` block): runs send no spans.
    traces_endpoint: str = ""
    # The business's sandbox cache front (docs/caches.md; the lab's
    # docs/sandbox-cache.md): where its shells fetch an archive a trusted
    # job announced, `caches.front`. '': no cache is read, as before.
    cache_front: str = ""
    # The incremental Plan (agentlib/incremental.py; docs/how-it-works.md,
    # "The incremental Plan"), `plan.incremental`: off, shadow or on. The
    # repository variable AGENTS_PLAN_INCREMENTAL, when set to one of them,
    # overrides it.
    plan_incremental: str = "off"
    # `plan.incremental_skip`: the per-issue kinds `on` always reads from
    # GitHub (agentlib/incremental.py KINDS).
    plan_incremental_skip: tuple = ()
    # `plan.incremental_pulls`: the engine's pull request reads, judged by
    # the lab's bus (agentlib/prshadow.py): off or shadow (the default). Never
    # on: memory can't tell when a pull request stops being mergeable.
    # Nothing of it while `plan.incremental` is off.
    plan_incremental_pulls: str = "shadow"
    # `plan.incremental_checks`: the check reads (a commit's check runs,
    # statuses and workflow runs, and the default branch's), judged by the
    # bus's check events (agentlib/checkshadow.py): off, shadow (the default)
    # or on, which answers a settled one from memory. Nothing of it while
    # `plan.incremental` is off.
    plan_incremental_checks: str = "shadow"
    # `plan.memory_trace`: Plan traces its own memory (agentlib/memtrace.py)
    # and names, after each phase, the files and lines it grew most at. Off
    # by default: on for a tick or two, to find what holds the memory.
    plan_memory_trace: bool = False
    # The business's lab git mirror (agentlib/gitmirror.py; the lab's
    # docs/git-mirror.md), `caches.git_mirror`: a work run clones from it when
    # it is current. '': from GitHub, as before.
    git_mirror: str = ""
    # What the plans cost, for the spend split (agentlib/costs.py): each
    # subscription's monthly price in dollars (`traces.plans`), and the
    # lab's models at a figure per million
    # tokens (`traces.lab_usd_per_million_tokens`). Unset: that share is $0
    # and the page says no price is set.
    traces_plans: dict = field(default_factory=dict)
    # Each subscription: {name, plan, usd, payer} (`traces.subscriptions`).
    traces_subscriptions: tuple = ()
    traces_lab_usd_per_million: float = 0.0
    copilot_plan_credits: int = 20000
    # `copilot.owner_credits`: how much of it is kept back for the owner's own
    # editor, which the gateway does not see (the doctor's `plan_pace`).
    copilot_owner_credits: int = 0
    copilot_engine_monthly_credits: int = 0
    # `copilot.shared_with` (docs/copilot.md, "One plan, two companies"):
    # the other businesses on the same Copilot plan and the plan size each
    # one's business.yml gives, {name: credits}. The doctor shows each one's
    # part of the month and raises a notice when the sizes differ. {}: the
    # plan is this business's alone.
    copilot_shared_with: dict = field(default_factory=dict)
    # What fits (docs/schedules.md, "What fits the model"): the context, in
    # tokens, of the lab model (the smallest of its deployments) and of the
    # gateway's model; how many characters a token of our files is, in
    # tenths (measured); and how much of a run's files goes into its first
    # message, in tokens (the rest it reads with `read_file`). 0: unknown,
    # and the engine then assumes the defaults below.
    schedule_context_tokens: int = 0
    schedule_gateway_context_tokens: int = 0
    schedule_chars_per_token_tenths: int = 0
    schedule_pack_tokens: int = 0
    merge_method: str = "squash"
    # `commits.attribution` (docs/new-business.md): whether an agent's commits
    # and pull requests may carry an AI tool's attribution lines
    # ("Co-Authored-By: Claude ...", "Generated with ..."). False for a
    # business whose repositories refuse them: the agent's Claude Code runs
    # with its own attribution off, and the checks refuse any such line.
    commit_attribution: bool = True
    # `org_pr_rule` (docs/how-it-works.md, "A company's own rule for pull
    # requests"): the organisation's own rule for agents' pull
    # requests (its line limit, what it leaves out of the count, the paths it
    # protects), applied with the engine's own, the stricter winning
    # (agentlib/orgrule.py). None: the company has none.
    org_pr_rule: orgrule.OrgPrRule | None = None
    # `builders` (agentlib/builderprs.py; docs/how-it-works.md, "Builders'
    # pull requests"): the builders' own GitHub accounts and the label that
    # sends one of their pull requests to the reviewer and the merge. None:
    # builders' pull requests are a person's to merge, as before.
    builders: "object | None" = None
    # `release_prs` (agentlib/releaseprs.py; docs/how-it-works.md, "Release pull requests"):
    # a release schedule's release and package bump pull requests that land on green checks and a
    # content check alone. None, or `on: false`: a reviewer merges them, as before.
    release_prs: "object | None" = None
    # What a broker that gives no clear word means for GitHub's tick (scripts/tick_turn.py; docs/security.md, "Whose tick counts").
    github_tick: str = TICK_COUNTS
    existing_tests_judged: bool = False     # business.yml `existing_tests: judged`: any "Done when" lets a run edit an existing test, for the test reviewer to judge
    owner_tests: dict = field(default_factory=dict)     # where that counts, and the tests it leaves shut: owners-tests.yml beside business.yml (agentlib/ownertests.py)
    work_order: str = workorder.RANKED      # which ticket is next (agentlib/workorder.py): `ranked`, or `before` (as before 2026-12-17)
    filing: filing_mod.Filing = filing_mod.Filing()      # one request, one ticket (agentlib/filing.py)
    shares: str = worth_mod.OFF     # the companies' shares of the shared plans (agentlib/worth.py `yields`): unused, trial, decides
    share_pct: int = 50             # this company's part of them, in percent
    worth_compare_until: str = ""   # while worth decides, the last day each start's line says what the order before it would have started
    worth: str = worth_mod.OFF      # the worth of a ticket for its size (agentlib/worth.py): unused, trial, decides
    ticket_style_enforce: bool = False      # refuse a ghost's or a schedule's ticket below docs/ticket-style.md after the rewrite pass
    # `public_words` (docs/security.md, "A promise, a price or a legal page"; agentlib/publicwords.py):
    # {repository: {"paths": (...), "always": (...)}}, and whether a ghost may start a ticket for such words.
    public_words: dict = field(default_factory=dict)
    public_words_start: bool = True
    # Whether the page reader's answer decides (agentlib/pagereview.py): `beside` records it, `decides`.
    public_words_reader: str = "beside"
    # `public_guard` (docs/security.md, "What may reach a public
    # repository"): the business's own private words and patterns, which
    # nothing the system publishes in a public repository may hold
    # (agentlib/publicguard.py). Private network addresses are refused
    # whatever this says.
    public_terms: tuple = ()
    public_patterns: tuple = ()
    # `public_guard.sites`: private repositories whose content is published
    # anyway (a website deployed from it), lowercased. A change there is held
    # to the guard as in a public repository (work.py `check_bundle`).
    public_sites: tuple = ()
    # `public_guard.compare_code`: a change to a public repository is compared
    # with the private repositories' code (agentlib/privatecopy.py).
    # `public_guard.engine_copies`: private copies of the control repository,
    # whose engine files are as public as the engine's own.
    public_compare_code: bool = False
    public_engine_copies: tuple = ()
    # `read_sources.canon` (docs/how-it-works.md, "What the sandbox cannot
    # read"): read sources (`repo:path#section`, agentlib/task.py)
    # every lore, canon or art ticket (`work_gpt.claude_for`) carries in its
    # brief, on top of the `agent-may-read:` lines it names itself.
    read_canon: tuple = ()
    # `own_names` (docs/lead.md, "Questions for the founders"): the
    # business's products, plans and features, kept whole by the store's
    # name screen in a founder question.
    own_names: tuple = ()
    # `system_accounts` (docs/lead.md, "The item's title"): the tracker user
    # ids that are the business's own systems, not people (an app's account
    # is one without being named): the lead may rewrite the title of an item
    # one of them created.
    system_accounts: tuple = ()
    # `figures` (docs/lead.md, "Figures in a question"): {word: {read, field,
    # words, unit, label, cost_of_revenue, never_compare_with}}, a figure's
    # live source in the business's admin reads and how a question may name it.
    figures: dict = field(default_factory=dict)
    # `sessions` (docs/sessions.md, "Transcripts"): what a ghost's run
    # streams to the session store as it works. Off unless the business
    # turns it on: it changes what leaves a sandbox. `secret_patterns`: the
    # business's own secret shapes, scrubbed from every line on top of the
    # engine's (agentlib/scrub.py).
    sessions_transcript: bool = False
    sessions_secret_patterns: tuple = ()
    # `sessions.steer` (docs/sessions.md, "A note to a running ghost"): a
    # person may steer a running ghost (a note it must acknowledge), and a
    # ghost answers notes in words that leave its sandbox. Off unless on.
    sessions_steer: bool = False
    # `sessions.run_words`: the broker opens in the store what each run may read of earlier runs, and who may read it
    # (docs/sessions.md, "What a run may read of earlier runs"). Only once its broker takes the word.
    sessions_run_words: bool = False
    # `sessions.orders` (docs/sessions.md, "Orders"): an owner may stop,
    # pause and resume a ghost's work from any screen, in the run itself.
    sessions_orders: bool = False
    # `sessions.wheel` (docs/sessions.md, "The wheel"): an owner may take a
    # running ghost's terminal and hand it back. Needs `sessions.orders` (the
    # wheel holds the ghost with the orders' hold). Off unless on.
    sessions_wheel: bool = False
    # `sessions.schedule_edits` (docs/sessions.md, "The Schedules screen"):
    # an owner's change to a job from the screen (when, model, skip
    # unchanged, duplicate, remove) is made by the tick as a pull request
    # to this repository and merged on that choice. Off unless on.
    sessions_schedule_edits: bool = False
    # `sessions.forge` (docs/sessions.md, "Work in the channels"): the lab
    # forge's web address (`web`, https) for the links to a ghost's work
    # branch in its ticket's thread, and who may see them (`readers`:
    # `owners`, the default, or `members`): the forge is reached from the lab
    # only. Without `web`, no post links the forge.
    sessions_forge_web: str = ""
    sessions_forge_readers: str = "owners"
    # `sessions.forge.people`: who an account on the forge is on GitHub, by the account's
    # number there: a person of allowed_actors, the App. Any other account is nobody the business knows.
    sessions_forge_people: dict = field(default_factory=dict)
    timezone: str = "UTC"
    accounts_source: str = "broker"
    # `accounts.sign_in_command`: the owner's command that signs Claude
    # account `{n}` in again, for the doctor's `signed_out` card; "" none.
    accounts_sign_in_command: str = ""
    # `events.early_tick` (docs/events.md): the heartbeat waits on the
    # broker's bell for events on the bus, as it does for Plane's with
    # `tickets.plane.early_tick`. Off unless on.
    events_early_tick: bool = False
    # Where each named machine ledger is to be written (docs/sessions.md, "The store as the ledgers' record"):
    # {store name: github | dual | store}. One not named is written as comments, and its writers ask nobody.
    ledger_sources: dict = field(default_factory=dict)
    # `events.app` (docs/security.md, "The events App"): the business's
    # events App's bot login, the one identity the account broker dispatches
    # workflows with: the tick keeper's restart of the heartbeat chain, and
    # VECTOR's desk (an owner's start from the app, a join by the calendar).
    # Empty: nothing the broker dispatches is taken here.
    events_app: str = ""
    # `merge_queue.app` (docs/merge-queue.md): the merge queue's App's bot
    # login. Its `dequeued` records count, beside the engine's own and the
    # allowed actors': without it a head the queue took out is queued again.
    merge_queue_app: str = ""
    # `tickets.plane` (docs/plane.md); None: no Plane.
    plane: PlaneTickets | None = None
    # `tickets.linear` (docs/linear.md); None: no Linear.
    linear: PlaneTickets | None = None
    # `people`: a person's GitHub login -> their display name in each
    # tracker ({"plane": "...", "linear": "..."}), for the assignee of items
    # the system creates (docs/tickets.md, "Creating items").
    people: dict = field(default_factory=dict)
    # `hub` (docs/hub.md): the business's internal ghost workspace in the
    # lab's Plane and how tickets of its own tracker are mirrored there;
    # None: no hub.
    hub: "HubSettings | None" = None
    # `system_work` (docs/meetings.md, "Complaints about the system"): where
    # what a call says about the agent system itself goes. Home: this
    # business's own Plane project holds the system's work; otherwise the wrap-up reports it to the broker, which the home
    # business's broker reads, and nothing of it reaches this tracker.
    system_work: "SystemWork" = field(default_factory=lambda: SystemWork())

    def coordinator(self) -> str:
        """The GitHub login of the person `people` names as the coordinator, or ''."""
        return next((login for login, names in self.people.items() if names.get("role") == "coordinator"), "")

    def tracker_name(self, login: str, kind: str) -> str:
        """The display name `people` gives this person in that tracker, or ''."""
        return (self.people.get(login) or {}).get(kind, "")

    @property
    def queue_record_logins(self) -> frozenset:
        """Whose merge queue records are believed, in this one place for every
        reader of them (the tick, the readiness check, a fix run, the shift
        doctor): the engine's own login, the allowed actors' and the queue's
        App's. The queue writes as its App since it runs in the lab; until
        2026-12-17 nothing here believed that login, so every head it took
        out was queued again."""
        return frozenset(login for login in (self.bot_login, *self.allowed_actors, self.merge_queue_app) if login)

    def opened_by_ours(self, item: dict) -> bool:
        """Is this issue, pull request or comment (as GitHub gives it) a
        member's: an account business.yml names (`allowed_actors`,
        `builders.logins`), or a member, owner or collaborator as GitHub
        says? In this one place for every reader but the broker, which has
        no business.yml. GitHub's word alone does not do: it tells an App
        nothing of a private membership, so until 2026-12-27 a builder's
        pull request read there like a stranger's. Never a bot: a caller
        that takes the system's own names them itself. It says who wrote it,
        not that the words are an order: they stay data."""
        user = item.get("user") or {}
        login = str(user.get("login") or "").lower()
        if not login or login.endswith("[bot]") or user.get("type") == "Bot":
            return False
        named = (*self.allowed_actors, *(self.builders.logins if self.builders is not None else ()))
        return item.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR") or login in {name.lower() for name in named}

    @property
    def trackers(self) -> tuple:
        """The configured ticket sources' kinds (docs/tickets.md), in a
        fixed order: `plane`, then `linear`."""
        return tuple(kind for kind in TRACKERS if getattr(self, kind) is not None)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def tests_judged(self, repo: str) -> bool:
        """Does any "Done when" open this repository's existing tests to the test reviewer's word? Only where somebody listed the owner's."""
        return self.existing_tests_judged and repo.lower() in self.owner_tests

    def label(self, key: str) -> str:
        return self.labels[key]

    def person_files(self, repo: str) -> tuple:
        """Another repository's files that decide who may approve, which a person merges (`review.person_merges`)."""
        return self.review_person_merges.get(str(repo or "").lower(), ())

    def limit(self, key: str):
        return self.limits[key]

    def is_trial(self, name: str) -> bool:
        """Is this a trial repository (`scope.trial_repos`)?"""
        return (name or "").lower() in {trial.lower() for trial in self.trial_repos}

    def excluded_reason(self, repo: dict, trial_ok: bool = False) -> str | None:
        """Why the planner leaves a repository alone, or None when it is in.

        A trial repository is out unless `trial_ok`: only the planner's
        ticket path, work.py and review.py pass it, and even then a public
        one is out.

        `repo` is a repository object from the API. The control repo is
        excluded unless `scope.control_repo` is `gated`: then ghosts may build
        there, and what touches a closed or gated path merges on two approvals
        or, when it decides who may approve, by a person's hand
        (docs/security.md, "What ghosts never change").
        """
        name = repo.get("name", "")
        if not NAME_RE.match(name):
            return "unusual name"
        if self.is_trial(name):
            # A trial repository (`scope.trial_repos`): only a ticket's own
            # run asks with `trial_ok`; every other job leaves it out.
            if not trial_ok:
                return "a trial repository (`scope.trial_repos`): only a ticket's own run goes there"
            if repo.get("visibility") == "public" or repo.get("private") is False:
                return "a trial repository is never public (`scope.trial_repos`), and this one is"
        if name.lower() == self.control_repo.lower() and self.control_repo_mode != "gated":
            return "the control repo"
        for pattern in self.exclude_repos:
            if fnmatch.fnmatchcase(name.lower(), pattern.lower()):
                return f"excluded by `{pattern}`"
        if repo.get("archived") and self.skip_archived:
            return "archived"
        if repo.get("fork") and self.skip_forks:
            return "fork"
        if self.is_public(repo) and not self.include_public:
            return "public (`scope.include_public` is false)"
        if repo.get("disabled"):
            return "disabled"
        return None

    def max_lines(self) -> int:
        """The stricter of the engine's `max_changed_lines` and the
        organisation's own limit (`org_pr_rule`), for estimates made before
        a start (the size check). The verify step counts each its own way."""
        limit = self.limit("max_changed_lines")
        org = getattr(self.org_pr_rule, "max_changed_lines", 0) or 0
        return min(limit, org) if org else limit

    def high_risk(self, path: str) -> bool:
        """Does this path call for a second reviewer?"""
        return any(globs.match_any_segment(pattern, path, ignore_case=True) for pattern in self.high_risk_paths)

    def second_after_publish(self, writer: str) -> bool:
        """Is this writer's second review given on the published pull request
        alone? GPT's under `after_claude` with a wait set: the planner starts
        it, and merges nothing of GPT's without it, so the run that wrote the
        change needs no Claude account."""
        return writer == "gpt" and self.work_gpt_merge == "after_claude" and self.work_gpt_claude_wait_minutes > 0 and bool(self.review_second)

    def gateway_second(self, writer: str) -> bool:
        merge = {"gpt": self.work_gpt_merge, "lab": self.work_local_merge}.get(writer)
        return self.review_second == "gateway" and merge != "after_claude"

    @property
    def start_cap(self) -> int:
        """Starts per issue per labelling: the first run, the fix rounds, and
        one clean restart."""
        return self.limits["max_fix_attempts"] + 2

    def is_public(self, repo: dict) -> bool:
        visibility = repo.get("visibility")
        if visibility:
            return visibility == "public"
        return not repo.get("private", True)

    def runner_for(self, repo: dict) -> str:
        """Where a repository's agent jobs run: `runners.public` for public
        repositories, `runners.lane` for the rest. A business may name the
        same runner for both."""
        return self.public_runner if self.is_public(repo) else self.lane


@dataclass(frozen=True)
class HubSettings:
    """`hub` in business.yml (docs/hub.md)."""
    workspace: str
    project: str
    mirror_from: str              # "linear", or "" (nothing to mirror: Plane is the tracker)
    body: str                     # "link_only" (the default) or "full"
    titles: str                   # "neutral" (the default) or "tracker"
    trusted_authors: tuple = ()   # the tracker's user ids whose tickets may be copied in full


@dataclass(frozen=True)
class SystemWork:
    """`system_work` in business.yml (docs/meetings.md, "Complaints about
    the system"). `home`: this business's tracker holds the agent system's
    own work, in its Plane project `project`; `words`: more words that mark
    an item of a call as about the system, beside the model's own sorting."""
    home: bool = False
    project: str = ""
    words: tuple = ()


def _system_work(data, trackers: dict) -> SystemWork:
    """`system_work`, or the default (report it to the broker) when absent.
    Strict: unknown keys are errors."""
    if data is None:
        return SystemWork()
    if not isinstance(data, dict):
        raise ConfigError("`system_work` must be a mapping")
    _unknown(data, ("home", "project", "words"), "system_work")
    home = data.get("home", False)
    if not isinstance(home, bool):
        raise ConfigError("`system_work.home` is true or false")
    project = data.get("project", "")
    if not isinstance(project, str) or (project and not re.match(r"^[A-Z0-9]{1,12}$", project)):
        raise ConfigError("`system_work.project` is a Plane project identifier, like BROMI")
    if home and (trackers.get("plane") is None or trackers["plane"].project(project) is None):
        raise ConfigError("`system_work.home` needs `system_work.project`, one of `tickets.plane.projects`")
    words = data.get("words", [])
    if not isinstance(words, list) or len(words) > 30 or not all(isinstance(w, str) and re.match(r"^[A-Za-z0-9][A-Za-z0-9 '._-]{0,39}$", w) for w in words):
        raise ConfigError("`system_work.words` is a list of at most 30 short words or phrases")
    return SystemWork(home=home, project=project if home else "", words=tuple(words))


FORGE_KINDS = ("work", "review", "schedule")


def _forge_runs(data, accounts_source: str) -> dict:
    """`forge_runs`, or {} when absent: {repository: the kinds of run it starts on the forge}. Strict."""
    if data is None:
        return {}
    if not isinstance(data, dict) or not all(isinstance(name, str) and NAME_RE.match(name) for name in data):
        raise ConfigError("`forge_runs` maps repository names to lists of the kinds of run that start on the lab's forge")
    if len({name.lower() for name in data}) != len(data):
        raise ConfigError("`forge_runs` names each repository once")
    if data and accounts_source != "broker":
        raise ConfigError("`forge_runs` needs `accounts.source: broker`: the account broker starts those runs")
    for name, kinds in data.items():
        if not isinstance(kinds, list) or not all(isinstance(kind, str) and kind in FORGE_KINDS for kind in kinds) or len(set(kinds)) != len(kinds):
            raise ConfigError(f"`forge_runs.{name}` lists some of {', '.join(FORGE_KINDS)}, each once")
    return {name: tuple(kinds) for name, kinds in data.items()}


HUB_BODIES, HUB_TITLES, HUB_SOURCES = ("link_only", "full"), ("neutral", "tracker"), ("linear",)
_HUB_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _hub(data, trackers: dict) -> "HubSettings | None":
    """`hub`, or None when absent. Strict: unknown keys are errors."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ConfigError("`hub` must be a mapping")
    _unknown(data, ("plane", "mirror"), "hub")
    plane = _need(data, "plane", dict, "hub.")
    _unknown(plane, ("workspace", "project"), "hub.plane")
    workspace = _match(_need(plane, "workspace", str, "hub.plane."), re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$"), "`hub.plane.workspace`")
    project = _match(_need(plane, "project", str, "hub.plane."), re.compile(r"^[A-Z0-9]{1,12}$"), "`hub.plane.project`")
    mirror = data.get("mirror", {})
    if not isinstance(mirror, dict):
        raise ConfigError("`hub.mirror` must be a mapping")
    _unknown(mirror, ("from", "body", "titles", "trusted_authors"), "hub.mirror")
    source = mirror.get("from", "")
    if source not in ("",) + HUB_SOURCES:
        raise ConfigError(f"`hub.mirror.from` is one of {', '.join(HUB_SOURCES)}")
    if trackers.get("plane") is not None and trackers["plane"].workspace != workspace:
        raise ConfigError("`hub.plane.workspace` is the workspace of `tickets.plane` (the broker acts in one workspace per business)")
    if source and trackers.get(source) is None:
        raise ConfigError(f"`hub.mirror.from: {source}` needs `tickets.{source}`")
    body, titles = mirror.get("body", "link_only"), mirror.get("titles", "neutral")
    if body not in HUB_BODIES:
        raise ConfigError("`hub.mirror.body` is link_only (the default: the tracker may hold customer details) or full")
    if titles not in HUB_TITLES:
        raise ConfigError("`hub.mirror.titles` is neutral (the default) or tracker")
    trusted = mirror.get("trusted_authors", [])
    if not isinstance(trusted, list) or len(trusted) > 20 or not all(isinstance(t, str) and _HUB_UUID.match(t) for t in trusted):
        raise ConfigError("`hub.mirror.trusted_authors` is a list of at most 20 of the tracker's user ids")
    return HubSettings(workspace=workspace, project=project, mirror_from=source, body=body, titles=titles, trusted_authors=tuple(trusted))


def _need(data: dict, key: str, kind, where: str = ""):
    if key not in data:
        raise ConfigError(f"missing `{where}{key}`")
    value = data[key]
    if kind is int and isinstance(value, bool):
        raise ConfigError(f"`{where}{key}` must be a number")
    if not isinstance(value, kind):
        raise ConfigError(f"`{where}{key}` must be a {getattr(kind, '__name__', kind)}")
    return value


# What `work_gpt.claude_for` holds when business.yml says nothing: lore, canon
# and art are Claude's by default (docs/how-it-works.md, "Which model writes").
CLAUDE_FOR = ("lore", "canon", "art")

def _match(value: str, regex, what: str) -> str:
    if not isinstance(value, str) or not regex.match(value):
        raise ConfigError(f"{what} has an unexpected shape: {value!r}")
    return value


def _shell_sets(data, lane: str) -> tuple:
    """`runners.shells`: each shell set by its own runner label, with `arch`
    (amd64 or arm64), `runners` (how many at once, 0 to 64; 0 lists a set
    the planner never picks), `sizes` (the sandbox sizes it takes; standard
    when left out), `places` (the sandboxes the lab holds, where `runners`
    is another count) and `lab_read` (its runners read the lab: only
    `lab` tickets go there). Never a lane's label: a model job sent there
    would run beside the credentials the shell keeps it from."""
    from . import projects        # it imports this module
    if not isinstance(data, dict):
        raise ConfigError("`runners.shells` must be a mapping of runner labels")
    out = []
    for label, spec in data.items():
        _match(label, _RUNNER_RE, "a `runners.shells` label")
        if label in (lane, f"{lane}-amd64"):
            raise ConfigError(f"`runners.shells.{label}` is the lane's own label; a shell set has its own")
        if not isinstance(spec, dict):
            raise ConfigError(f"`runners.shells.{label}` must be a mapping with `arch` and `runners`")
        _unknown(spec, ("arch", "runners", "lab_read", "sizes", "places"), f"runners.shells.{label}")
        arch = _need(spec, "arch", str, f"runners.shells.{label}.")
        if arch not in SHELL_ARCHES:
            raise ConfigError(f"`runners.shells.{label}.arch` is one of {', '.join(SHELL_ARCHES)}")
        count = _need(spec, "runners", int, f"runners.shells.{label}.")
        if not 0 <= count <= MAX_SHELL_RUNNERS:
            raise ConfigError(f"`runners.shells.{label}.runners` is 0 to {MAX_SHELL_RUNNERS}")
        places = spec.get("places")
        if places is not None and (type(places) is not int or not 1 <= places <= MAX_SHELL_RUNNERS):
            raise ConfigError(f"`runners.shells.{label}.places` is 1 to {MAX_SHELL_RUNNERS}")
        lab_read = spec.get("lab_read", False)
        if not isinstance(lab_read, bool):
            raise ConfigError(f"`runners.shells.{label}.lab_read` is true or false")
        sizes = spec.get("sizes", [projects.DEFAULT_SANDBOX])
        if not isinstance(sizes, list) or not sizes or any(s not in projects.SANDBOXES for s in sizes) or len(set(sizes)) != len(sizes):
            raise ConfigError(f"`runners.shells.{label}.sizes` is a list of {', '.join(projects.SANDBOXES)}, each once")
        out.append(ShellSet(label=label, arch=arch, runners=count, lab_read=lab_read, sizes=tuple(sizes), places=places))
    return tuple(out)


def _unknown(data: dict, known, where: str):
    extra = sorted(set(data) - set(known))
    if extra:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(extra)}")


def parse(text: str, need_timezone: bool = True, roster=None, homes: str | None = None) -> Config:
    """`need_timezone=False` skips the one check that needs something beyond
    the standard library (the system's time zone data): for the ticket
    jobs, on whose machine nothing is installed. `Config.tz` then fails
    when it is used, which a ticket job never does. `roster`: the ids of
    the public identity index, which `tickets.plane.ghosts` is checked
    against (None: not checked; `load` passes them)."""
    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as error:
        raise ConfigError(f"business.yml: {error}") from error

    _unknown(
        data,
        (
            "business", "org", "control_repo", "bot_login", "allowed_actors", "runners",
            "exclude_repos", "skip_archived", "skip_forks", "scope", "labels", "limits", "review",
            "agent_model", "work_gpt", "work_local", "work_scout", "schedule_model", "schedule_local", "forge_schedules", "merge_method", "timezone", "accounts", "tickets", "people", "commits", "hub", "ticket_style",
            "public_guard", "public_words", "sessions", "copilot", "gemini", "writers", "events", "ledger_sources", "environment", "traces",
            "fix_rounds", "caches", "plan", "read_sources", "system_work", "own_names", "figures", "system_accounts", "org_pr_rule", "forge_runs",
            "builders", "release_prs", "merge_queue", "existing_tests", "work_order", "filing", "worth", "shares", "share", "worth_compare_until", "github_tick",
        ),
        "business.yml",
    )

    business = _need(data, "business", str)
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}$", business):
        raise ConfigError(f"`business` has an unexpected shape: {business!r}")
    org = _match(_need(data, "org", str), re.compile(r"^[A-Za-z0-9-]{1,39}$"), "`org`")
    control_repo = _match(_need(data, "control_repo", str), NAME_RE, "`control_repo`")
    bot_login = _match(_need(data, "bot_login", str), _LOGIN_RE, "`bot_login`")

    actors = _need(data, "allowed_actors", list)
    if not actors:
        raise ConfigError("`allowed_actors` must name at least one account")
    for actor in actors:
        _match(actor, _LOGIN_RE, "an `allowed_actors` entry")
        if actor.endswith("[bot]"):
            raise ConfigError("`allowed_actors` are people; the bot is `bot_login`")

    runners = _need(data, "runners", dict)
    _unknown(runners, ("lane", "public", "shells", "tests"), "runners")
    lane = _match(_need(runners, "lane", str, "runners."), _RUNNER_RE, "`runners.lane`")
    # Optional: the pool that runs the unit tests in a private repository (ci.yml's `pool` job,
    # scripts/tests_runner.py), when the lane is too small for them.
    if "tests" in runners:
        _match(runners["tests"], _RUNNER_RE, "`runners.tests`")
    public = _match(_need(runners, "public", str, "runners."), _RUNNER_RE, "`runners.public`")
    shell_sets = _shell_sets(runners.get("shells", {}), lane)

    excludes = data.get("exclude_repos", [])
    if not isinstance(excludes, list):
        raise ConfigError("`exclude_repos` must be a list")
    for pattern in excludes:
        _match(pattern, _GLOB_RE, "an `exclude_repos` entry")

    # Public repositories are left out unless the business says otherwise:
    # anyone can file an issue there.
    scope = data.get("scope", {})
    if not isinstance(scope, dict):
        raise ConfigError("`scope` must be a mapping")
    _unknown(scope, ("include_public", "open_web", "company_reads", "control_repo", "trial_repos", "trial_wait_minutes", "trial_starters", "ghost_trials"), "scope")
    include_public = scope.get("include_public", False)
    if not isinstance(include_public, bool):
        raise ConfigError("`scope.include_public` must be true or false")
    open_web = scope.get("open_web", False)
    if not isinstance(open_web, bool) and open_web != "trial":
        raise ConfigError("`scope.open_web` must be true, false or trial")
    company_reads = scope.get("company_reads", False)
    if not isinstance(company_reads, bool) and company_reads != "trial":
        raise ConfigError("`scope.company_reads` must be true, false or trial")
    control_repo_mode = scope.get("control_repo", "closed")
    if control_repo_mode not in ("closed", "gated"):
        raise ConfigError("`scope.control_repo` must be closed or gated")
    # Trial repositories (docs/how-it-works.md, "Trial repositories"): exact
    # names, never the control repository, never also excluded.
    trial_repos = scope.get("trial_repos", [])
    trial_starters = scope.get("trial_starters", [])
    if (not isinstance(trial_starters, list) or len(trial_starters) > 5
            or not all(isinstance(a, str) and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", a) for a in trial_starters)):
        raise ConfigError("`scope.trial_starters` lists at most five GitHub logins")
    if open_web == "trial" and not trial_repos:
        raise ConfigError("`scope.open_web: trial` needs `scope.trial_repos`: it counts only there")
    if company_reads == "trial" and not trial_repos:
        raise ConfigError("`scope.company_reads: trial` needs `scope.trial_repos`: it counts only there")
    ghost_trials = scope.get("ghost_trials", False)
    if not isinstance(ghost_trials, bool) and ghost_trials != "trial":
        raise ConfigError("`scope.ghost_trials` must be true, false or trial")
    if ghost_trials == "trial" and not trial_repos:
        raise ConfigError("`scope.ghost_trials: trial` needs `scope.trial_repos`: it counts only there")
    if trial_starters and not trial_repos:
        raise ConfigError("`scope.trial_starters` needs `scope.trial_repos`: it counts only there")
    trial_wait = scope.get("trial_wait_minutes", 45)
    if isinstance(trial_wait, bool) or not isinstance(trial_wait, int) or not 0 <= trial_wait <= 1440:
        raise ConfigError("`scope.trial_wait_minutes` is a whole number of minutes from 0 to 1440")
    if not isinstance(trial_repos, list) or any(not isinstance(name, str) or not NAME_RE.match(name) for name in trial_repos):
        raise ConfigError("`scope.trial_repos` must be a list of repository names")
    if len({name.lower() for name in trial_repos}) != len(trial_repos):
        raise ConfigError("`scope.trial_repos` names each repository once")
    for name in trial_repos:
        if name.lower() == control_repo.lower():
            raise ConfigError("`scope.trial_repos` cannot name the control repository")
        if any(fnmatch.fnmatchcase(name.lower(), pattern.lower()) for pattern in excludes):
            raise ConfigError(f"`scope.trial_repos`: {name} is also in `exclude_repos`; a trial repository is listed once, in `scope.trial_repos`")

    labels = _need(data, "labels", dict)
    _unknown(labels, LABEL_KEYS + tuple(OPTIONAL_LABELS), "labels")
    labels = {**OPTIONAL_LABELS, **labels}
    for key in LABEL_KEYS + tuple(OPTIONAL_LABELS):
        _match(_need(labels, key, str, "labels."), _LABEL_RE, f"`labels.{key}`")
    if len(set(labels.values())) != len(labels):
        raise ConfigError("every label in `labels` must be different")

    limits_in = data.get("limits", {})
    if not isinstance(limits_in, dict):
        raise ConfigError("`limits` must be a mapping")
    _unknown(limits_in, LIMIT_DEFAULTS, "limits")
    limits = dict(LIMIT_DEFAULTS)
    for key, value in limits_in.items():
        if key in NONE_LIMITS and value == "none":
            limits[key] = NO_LIMIT
            continue
        if key in FLOAT_LIMITS and isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,6})?", value):
            # business.yml's reader keeps a decimal as text (agentlib/miniyaml.py).
            value = float(value)
        if isinstance(value, bool) or not isinstance(value, (float, int) if key in FLOAT_LIMITS else int):
            raise ConfigError(f"`limits.{key}` must be a number")
        low, high = LIMIT_RANGES[key]
        if not low <= value <= high:
            raise ConfigError(f"`limits.{key}` must be between {low} and {high}")
        limits[key] = value

    review = {**_need(data, "review", dict)}; trial_models, plan_second = review.pop("trial_models", []) or [], review.pop("plan_second_model", "") or ""  # noqa: E702 - read below, with the seats
    _unknown(review, ("gateway_url", "prefilter_model", "first_pass_model", "gate_model", "gate_fallback_models", "second_reviewer", "second_models", "high_risk_paths", "vision_model", "vision_api",
                      "vision_family", "vision_fallback_models", "model_families", "gpt_gate", "gpt_gate_daily", "second_not_writer", "second_skips_docs_and_new_tests",
                      "one_review_first", "gated_merge", "person_merges", "lab_reviews_at_once", "lab_thinking_budget"), "review")
    # Each gateway model's family (`claude`, `gpt`, `lab`), for the names that
    # do not say it (the lab's own models): docs/how-it-works.md, "Which model
    # writes". An unnamed model is `unknown`, which never counts as another
    # family than the writer's.
    # `gemini` reviews and never writes (verdict.REVIEW_FAMILIES).
    model_families = review.get("model_families", {}) or {}
    if not isinstance(model_families, dict) or len(model_families) > 40 or any(
            not isinstance(k, str) or not _MODEL_RE.match(k) or v not in ("claude", "gpt", "lab", "gemini") for k, v in model_families.items()):
        raise ConfigError("`review.model_families` maps model names to claude, gpt, lab or gemini")
    gateway = _match(_need(review, "gateway_url", str, "review."), _URL_RE, "`review.gateway_url`")
    gate_model = _match(_need(review, "gate_model", str, "review."), _MODEL_RE, "`review.gate_model`")
    if not gate_model:
        raise ConfigError("`review.gate_model` is needed: it is the reviewer whose verdict gates every push")
    # Further gate models, in order. One is asked only when the gateway says
    # the one before it cannot serve right now (scripts/review.py, ask_gate).
    fallbacks = review.get("gate_fallback_models", [])
    if not isinstance(fallbacks, list) or any(not isinstance(m, str) or not m or not _MODEL_RE.match(m) for m in fallbacks):
        raise ConfigError("`review.gate_fallback_models` must be a list of model names")
    if len(fallbacks) > MAX_GATE_FALLBACKS:
        raise ConfigError(f"`review.gate_fallback_models` names more than {MAX_GATE_FALLBACKS} models")
    if len(set([gate_model, *fallbacks])) != len(fallbacks) + 1:
        raise ConfigError("`review.gate_fallback_models` must name each model once, and not `review.gate_model` again")
    prefilter_model = _match(review.get("prefilter_model", ""), _MODEL_RE, "`review.prefilter_model`")
    gpt_gate = review.get("gpt_gate", "lab_first")
    if gpt_gate not in GPT_GATES:
        raise ConfigError("`review.gpt_gate` must be `lab_first` or `frontier_first`")
    gpt_gate_daily = review.get("gpt_gate_daily", "") or ""
    if not isinstance(gpt_gate_daily, str) or (gpt_gate_daily and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", gpt_gate_daily)):
        raise ConfigError("`review.gpt_gate_daily` must be one gateway model, a plain name")
    second_not_writer = review.get("second_not_writer", False)
    if not isinstance(second_not_writer, bool):
        raise ConfigError("`review.second_not_writer` must be true or false")
    thinking = review.get("lab_thinking_budget", 0) or 0
    if not isinstance(thinking, int) or isinstance(thinking, bool) or not 0 <= thinking <= 100_000:
        raise ConfigError("`review.lab_thinking_budget` must be a whole number from 0 (no budget) to 100000")
    lab_at_once = review.get("lab_reviews_at_once", LAB_REVIEWS_AT_ONCE)
    if not isinstance(lab_at_once, int) or isinstance(lab_at_once, bool) or not 0 <= lab_at_once <= 100:
        raise ConfigError("`review.lab_reviews_at_once` must be a whole number from 0 (no cap) to 100")
    gated_merge = review.get("gated_merge", GATED_MERGE[0])
    if gated_merge not in GATED_MERGE:
        raise ConfigError("`review.gated_merge` must be `person` or `two_approvals`")
    try:
        person_merges = persons_elsewhere(review.get("person_merges"))
    except ValueError as error:
        raise ConfigError(f"`review.person_merges`: {error}") from None
    first_pass_model = _match(review.get("first_pass_model", ""), _MODEL_RE, "`review.first_pass_model`")
    if first_pass_model and model_families.get(first_pass_model) != "lab":
        raise ConfigError("`review.first_pass_model` must be a lab model named `lab` in `review.model_families`: the first pass costs no plan")
    # The design judge: the gate model unless named (docs/media.md, "The design judge").
    vision_model = _match(review.get("vision_model", ""), _MODEL_RE, "`review.vision_model`") or gate_model
    vision_api = review.get("vision_api", "responses")
    if vision_api not in ("responses", "chat"):
        raise ConfigError("`review.vision_api` must be `responses` or `chat`")
    vision_fallbacks = review.get("vision_fallback_models", [])
    if not isinstance(vision_fallbacks, list) or any(not isinstance(m, str) or not m or not _MODEL_RE.match(m) for m in vision_fallbacks):
        raise ConfigError("`review.vision_fallback_models` must be a list of model names")
    if len(vision_fallbacks) > MAX_GATE_FALLBACKS or len(set([vision_model, *vision_fallbacks])) != len(vision_fallbacks) + 1:
        raise ConfigError(f"`review.vision_fallback_models` names at most {MAX_GATE_FALLBACKS} models, each once, and not the judge model again")
    vision_family = review.get("vision_family", "")
    if not isinstance(vision_family, str) or (vision_family and not re.match(r"^[a-z][a-z0-9-]{0,30}$", vision_family)):
        raise ConfigError("`review.vision_family` must be a family name such as `openai` or `qwen`")
    second = review.get("second_reviewer", "")
    if second not in SECOND_REVIEWERS:
        raise ConfigError("`review.second_reviewer` must be `claude`, `gateway`, or empty")
    second_models = review.get("second_models", [])
    if (not isinstance(second_models, list) or any(not isinstance(m, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", m) for m in second_models)
            or len(second_models) > MAX_SECOND_MODELS or len(set(second_models)) != len(second_models)):
        raise ConfigError(f"`review.second_models` must name up to {MAX_SECOND_MODELS} distinct gateway models, each a plain name of at most 64 characters")
    if (second == "gateway") != bool(second_models):
        raise ConfigError("`review.second_models` is required only for `review.second_reviewer: gateway`")
    second_skips_plain = review.get("second_skips_docs_and_new_tests", False)
    if not isinstance(second_skips_plain, bool):
        raise ConfigError("`review.second_skips_docs_and_new_tests` must be true or false")
    one_review_first = review.get("one_review_first", True)
    if not isinstance(one_review_first, bool):
        raise ConfigError("`review.one_review_first` must be true or false")
    if (not isinstance(trial_models, list) or len(trial_models) > 3 or len(set(trial_models)) != len(trial_models)
            or any(not isinstance(m, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", m) for m in trial_models)):
        raise ConfigError("`review.trial_models` must name up to 3 distinct gateway models, each a plain name")
    if not isinstance(plan_second, str) or (plan_second and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", plan_second)):
        raise ConfigError("`review.plan_second_model` must be one gateway model's plain name")
    high_risk = review.get("high_risk_paths", list(DEFAULT_HIGH_RISK))
    if not isinstance(high_risk, list) or any(not isinstance(g, str) or not re.match(r"^[A-Za-z0-9._*?/-]{1,100}$", g) or not globs.valid(g) for g in high_risk):
        raise ConfigError("`review.high_risk_paths` must be a list of path globs")

    agent_model = _match(data.get("agent_model", ""), _MODEL_RE, "`agent_model`")
    # A ghost's coding run on GPT (docs/how-it-works.md, "Which model writes"):
    # Codex on the lab gateway's model. Absent: every run is Claude's.
    # A ghost's coding run on the lab's own model (the `lab` family): OpenCode
    # on the gateway's local model. Absent: no run is the lab's.
    work_local = data.get("work_local", {}) or {}
    if not isinstance(work_local, dict):
        raise ConfigError("`work_local` must be a mapping")
    _unknown(work_local, ("model", "merge", "context_tokens", "layer", "loop_guard", "max_running", "when_plans_out", "quick_first"), "work_local")
    work_local_model = _match(work_local.get("model", ""), _MODEL_RE, "`work_local.model`")
    work_local_merge = work_local.get("merge", "after_claude")
    if work_local_merge not in ("after_claude", "after_review"):
        raise ConfigError("`work_local.merge` must be after_claude or after_review")
    if work_local_merge == "after_review" and not second:
        raise ConfigError("`work_local.merge: after_review` requires `review.second_reviewer`")
    work_local_context = work_local.get("context_tokens", 131072)
    if not isinstance(work_local_context, int) or not 8192 <= work_local_context <= 2_000_000:
        raise ConfigError("`work_local.context_tokens` must be a whole number of tokens")
    # The trial's layers (opencode-trial PLAN.md): `none` or `ours`; any other
    # value is refused. A run's `layer` input may only name the configured one.
    work_local_layer = work_local.get("layer", "none")
    if work_local_layer not in ("none", "ours"):
        raise ConfigError("`work_local.layer` is none or ours")
    # The loop guard lives in our layer: only `ours` runs one.
    work_local_loop_guard = work_local.get("loop_guard", "stop_first")
    # `false` is off too (a bare `off` is refused by the YAML reader: quote it).
    if work_local_loop_guard is False:
        work_local_loop_guard = "off"
    if work_local_loop_guard not in ("stop_first", "redirect", "off"):
        raise ConfigError('`work_local.loop_guard` is stop_first, redirect, "off" or false')
    work_local_max_running = work_local.get("max_running", 0)
    if not isinstance(work_local_max_running, int) or isinstance(work_local_max_running, bool) or not 0 <= work_local_max_running <= 64:
        raise ConfigError("`work_local.max_running` must be a whole number from 0 to 64")
    when_out = work_local.get("when_plans_out")
    if when_out is not None and not isinstance(when_out, dict):
        raise ConfigError("`work_local.when_plans_out` must be a mapping")
    when_out = when_out or {}
    _unknown(when_out, ("skip_labels", "skip_lanes", "trial_routes"), "work_local.when_plans_out")
    out_skip = {}
    for key in ("skip_labels", "skip_lanes"):
        value = when_out.get(key, [])
        if not isinstance(value, list) or any(not isinstance(v, str) or not _LABEL_RE.match(v) for v in value):
            raise ConfigError(f"`work_local.when_plans_out.{key}` must be a list of names")
        out_skip[key] = tuple(v.lower() for v in value)
    trial_routes = when_out.get("trial_routes", [])
    if (not isinstance(trial_routes, list) or len(trial_routes) > 20 or len(set(map(str, trial_routes))) != len(trial_routes)
            or any(not isinstance(v, str) or not _ROUTE_RE.fullmatch(v) for v in trial_routes)):
        raise ConfigError("`work_local.when_plans_out.trial_routes` must be a list of at most 20 different routes, each `<kind>.<s|m|l|u>`")
    if "when_plans_out" in work_local and not work_local_model:
        raise ConfigError("`work_local.when_plans_out` needs `work_local.model`")
    work_scout = data.get("work_scout", {}) or {}
    if not isinstance(work_scout, dict):
        raise ConfigError("`work_scout` must be a mapping")
    _unknown(work_scout, ("model",), "work_scout")
    work_scout_model = _match(work_scout.get("model", ""), _MODEL_RE, "`work_scout.model`")
    quick_first = work_local.get("quick_first")
    if quick_first is not None:
        if not isinstance(quick_first, dict) or not work_local_model:
            raise ConfigError("`work_local.quick_first` is a mapping, and needs `work_local.model`")
        _unknown(quick_first, ("max_turns", "max_minutes", "trial_tickets", "keep_within_pct"), "work_local.quick_first")
        bounds = {"max_turns": (5, 40, 500), "max_minutes": (10, 30, 350), "trial_tickets": (1, 30, 1000), "keep_within_pct": (0, 20, 1000)}
        quick_first = {key: quick_first.get(key, default) for key, (_low, default, _high) in bounds.items()}
        for key, (low, _default, high) in bounds.items():
            value = quick_first[key]
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                raise ConfigError(f"`work_local.quick_first.{key}` must be a whole number from {low} to {high}")
    work_gpt = data.get("work_gpt", {}) or {}
    if not isinstance(work_gpt, dict):
        raise ConfigError("`work_gpt` must be a mapping")
    _unknown(work_gpt, ("model", "fallback_models", "merge", "claude_wait_minutes", "claude_for", "harness"), "work_gpt")
    # Which program writes a GPT run: `codex` (the default) or `opencode`
    # (the opencode trial's column C).
    work_gpt_harness = work_gpt.get("harness", "codex")
    if work_gpt_harness not in ("codex", "opencode"):
        raise ConfigError("`work_gpt.harness` is codex or opencode")
    work_gpt_model = _match(work_gpt.get("model", ""), _MODEL_RE, "`work_gpt.model`")
    from .verdict import model_family

    writer_fallbacks = work_gpt.get("fallback_models", [])
    if (not isinstance(writer_fallbacks, list) or len(writer_fallbacks) > writerfallback.MAX_FALLBACKS
            or any(not isinstance(m, str) or not m or not _MODEL_RE.fullmatch(m) or model_family(m) != "gpt" for m in writer_fallbacks)):
        raise ConfigError("`work_gpt.fallback_models` must list at most two GPT-family model names")
    if writer_fallbacks and (model_family(work_gpt_model) != "gpt" or work_gpt_harness != "codex"):
        raise ConfigError("`work_gpt.fallback_models` requires a GPT primary model and the codex harness")
    if len(set([work_gpt_model, *writer_fallbacks])) != len(writer_fallbacks) + 1:
        raise ConfigError("`work_gpt.fallback_models` must name each model once, and not the primary again")
    # When a change GPT wrote may merge: `after_claude` (the default: the lab's
    # gate reviews it, then it waits for a Claude review) or `on_gate` (the
    # lab's gate decides an ordinary path, as Claude's gate does).
    work_gpt_merge = work_gpt.get("merge", "after_claude")
    if work_gpt_merge not in ("after_claude", "after_review", "on_gate"):
        raise ConfigError("`work_gpt.merge` must be after_claude, after_review, or on_gate")
    claude_wait = work_gpt.get("claude_wait_minutes", 0)
    if isinstance(claude_wait, bool) or not isinstance(claude_wait, int) or not (claude_wait == 0 or 30 <= claude_wait <= 1440):
        raise ConfigError("`work_gpt.claude_wait_minutes` is 0 or 30 to 1440 whole minutes")
    if claude_wait and work_gpt_merge != "after_claude":
        raise ConfigError("`work_gpt.claude_wait_minutes` is for `work_gpt.merge: after_claude`")
    if work_gpt_merge == "after_review" and not second:
        raise ConfigError("`work_gpt.merge: after_review` requires `review.second_reviewer`")
    # Tickets Claude writes unless a person labels them `model:gpt`: lore,
    # canon and art, by a label or by a word in the title.
    claude_for = work_gpt.get("claude_for", {}) or {}
    if not isinstance(claude_for, dict):
        raise ConfigError("`work_gpt.claude_for` must be a mapping")
    _unknown(claude_for, ("labels", "words"), "work_gpt.claude_for")
    work_gpt_claude_for = {}
    for key in ("labels", "words"):
        values = claude_for.get(key, list(CLAUDE_FOR))
        if not isinstance(values, list) or len(values) > 50 or not all(isinstance(v, str) and 2 <= len(v.strip()) <= 50 for v in values):
            raise ConfigError(f"`work_gpt.claude_for.{key}` must be a list of up to 50 short words")
        work_gpt_claude_for[key] = tuple(v.strip().lower() for v in values)
    schedule_model = _match(data.get("schedule_model", ""), _MODEL_RE, "`schedule_model`")
    forge_schedules = _schedule_ids(data.get("forge_schedules", []), "`forge_schedules`")
    local = data.get("schedule_local", {}) or {}
    if not isinstance(local, dict):
        raise ConfigError("`schedule_local` must be a mapping")
    _unknown(local, ("model", "search_url", "structure_model", "gateway_model", "gateway_fallback_models", "context_tokens", "gateway_context_tokens",
                     "chars_per_token_tenths", "pack_tokens"), "schedule_local")
    fits = {}
    for key, low, high in (("context_tokens", 8_192, 4_000_000), ("gateway_context_tokens", 8_192, 4_000_000), ("chars_per_token_tenths", 10, 60),
                           ("pack_tokens", 4_000, 2_000_000)):
        value = local.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not (value == 0 or low <= value <= high):
            raise ConfigError(f"`schedule_local.{key}` must be a whole number from {low} to {high}")
        fits[key] = value
    gateway_model = _match(local.get("gateway_model", ""), _MODEL_RE, "`schedule_local.gateway_model`")
    gateway_fallbacks = local.get("gateway_fallback_models", [])
    if not isinstance(gateway_fallbacks, list) or len(gateway_fallbacks) > 2 or any(
            not isinstance(m, str) or not m or not _MODEL_RE.match(m) for m in gateway_fallbacks):
        raise ConfigError("`schedule_local.gateway_fallback_models` must be a list of at most two model names")
    if gateway_fallbacks and not gateway_model:
        raise ConfigError("`schedule_local.gateway_fallback_models` needs `schedule_local.gateway_model`: they are its fallbacks")
    if len(set([gateway_model, *gateway_fallbacks])) != len(gateway_fallbacks) + 1:
        raise ConfigError("`schedule_local.gateway_fallback_models` must name each model once, and not `schedule_local.gateway_model` again")
    structure_model = _match(local.get("structure_model", ""), _MODEL_RE, "`schedule_local.structure_model`")
    local_model = _match(local.get("model", ""), _MODEL_RE, "`schedule_local.model`")
    search_url = local.get("search_url", "")
    if search_url:
        search_url = _match(search_url, _URL_RE, "`schedule_local.search_url`").rstrip("/")
    if schedule_model == "local" and not local_model:
        raise ConfigError("`schedule_model: local` needs `schedule_local.model`: the lab model the jobs ask")
    # The owner's Copilot plan (docs/copilot.md): a fallback and a second
    # opinion, never the only path. No Copilot model may be anything's first
    # or only model; with the switch off (or no block) every Copilot model
    # is taken out of the fallback lists, so nothing asks one.
    plan = data.get("copilot", {}) or {}
    if not isinstance(plan, dict):
        raise ConfigError("`copilot` must be a mapping")
    _unknown(plan, ("on", "plan_credits", "engine_monthly_credits", "owner_credits", "shared_with"), "copilot")
    copilot_on = plan.get("on", False)
    if not isinstance(copilot_on, bool):
        raise ConfigError("`copilot.on` must be true or false")
    copilot_plan = plan.get("plan_credits", 20000)
    copilot_engine = plan.get("engine_monthly_credits", 0)
    copilot_owner = plan.get("owner_credits", 0)
    for name, value in (("plan_credits", copilot_plan), ("engine_monthly_credits", copilot_engine), ("owner_credits", copilot_owner)):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
            raise ConfigError(f"`copilot.{name}` must be a whole number of credits")
    copilot_shared = plan.get("shared_with", {}) or {}
    if not isinstance(copilot_shared, dict):
        raise ConfigError("`copilot.shared_with` must map each other business on the plan to its `plan_credits`")
    for name, value in copilot_shared.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name):
            raise ConfigError(f"`copilot.shared_with`: {name!r} is not a business's name in lower case (its gateway keys' prefix)")
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
            raise ConfigError(f"`copilot.shared_with.{name}` must be a whole number of credits")
    for name, value in (("review.gate_model", gate_model), ("review.prefilter_model", prefilter_model), ("review.vision_model", vision_model),
                        ("agent_model", agent_model), ("work_gpt.model", work_gpt_model), ("work_local.model", work_local_model),
                        ("schedule_local.model", local_model), ("schedule_local.structure_model", structure_model),
                        ("schedule_local.gateway_model", gateway_model)):
        if value.startswith("copilot-"):
            raise ConfigError(f"`{name}` names a Copilot model: the Copilot plan is only ever a fallback (docs/copilot.md)")
    # The paid Gemini API (docs/gemini.md): a reviewer family and a long
    # context after the plans, never anything's first model and never a
    # writer (Gemini reviews and never writes); with the switch off (or no
    # block) every paid Gemini route is taken out of every list.
    paid = data.get("gemini", {}) or {}
    if not isinstance(paid, dict):
        raise ConfigError("`gemini` must be a mapping")
    _unknown(paid, ("on", "monthly_cap_usd", "warn_pct", "fallback_pct"), "gemini")
    gemini_on = paid.get("on", False)
    if not isinstance(gemini_on, bool):
        raise ConfigError("`gemini.on` must be true or false")
    gemini_cap = paid.get("monthly_cap_usd", 0)
    if isinstance(gemini_cap, str) and re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,2})?", gemini_cap):
        gemini_cap = float(gemini_cap)
    if isinstance(gemini_cap, bool) or not isinstance(gemini_cap, (int, float)) or not 0 <= gemini_cap <= 100_000:
        raise ConfigError("`gemini.monthly_cap_usd` is the owner's monthly cap in dollars, 0 to 100000")
    if gemini_on and not gemini_cap:
        raise ConfigError("`gemini.on: true` needs `gemini.monthly_cap_usd`: the paid API never runs without a cap")
    gemini_warn, gemini_fallback = paid.get("warn_pct", GEMINI_WARN_PCT), paid.get("fallback_pct", GEMINI_FALLBACK_PCT)
    if (any(isinstance(v, bool) or not isinstance(v, int) for v in (gemini_warn, gemini_fallback))
            or not 1 <= gemini_warn < gemini_fallback <= 100):
        raise ConfigError("`gemini.warn_pct` and `gemini.fallback_pct` are whole percentages of the cap, the warning below the fallback, at most 100")
    for name, value in (("review.gate_model", gate_model), ("review.prefilter_model", prefilter_model), ("review.vision_model", vision_model),
                        ("review.first_pass_model", first_pass_model), ("agent_model", agent_model), ("work_gpt.model", work_gpt_model),
                        ("work_local.model", work_local_model), ("schedule_local.model", local_model),
                        ("schedule_local.structure_model", structure_model), ("schedule_local.gateway_model", gateway_model)):
        if geminiapi.is_paid(value):
            raise ConfigError(f"`{name}` names a paid Gemini route: it is only ever a reviewer or a fallback after the plans (docs/gemini.md)")
    # A writer's fallbacks are GPT's alone (`work_gpt.fallback_models`), so Gemini never writes.
    if not gemini_on:
        fallbacks = [m for m in fallbacks if not geminiapi.is_paid(m)]
        gateway_fallbacks = [m for m in gateway_fallbacks if not geminiapi.is_paid(m)]
        vision_fallbacks = [m for m in vision_fallbacks if not geminiapi.is_paid(m)]
        second_models = [m for m in second_models if not geminiapi.is_paid(m)]
        trial_models = [m for m in trial_models if not geminiapi.is_paid(m)]
        plan_second = "" if geminiapi.is_paid(plan_second) else plan_second
    if not copilot_on:
        fallbacks = [m for m in fallbacks if not m.startswith("copilot-")]
        gateway_fallbacks = [m for m in gateway_fallbacks if not m.startswith("copilot-")]
        vision_fallbacks = [m for m in vision_fallbacks if not m.startswith("copilot-")]
        second_models = [m for m in second_models if not m.startswith("copilot-")]
        gpt_gate_daily = "" if gpt_gate_daily.startswith("copilot-") else gpt_gate_daily
        trial_models = [m for m in trial_models if not m.startswith("copilot-")]
        plan_second = "" if plan_second.startswith("copilot-") else plan_second
        writer_fallbacks = [m for m in writer_fallbacks if not m.lower().startswith("copilot-")]
    traced = data.get("traces", {}) or {}
    if not isinstance(traced, dict):
        raise ConfigError("`traces` must be a mapping")
    _unknown(traced, ("endpoint", "plans", "subscriptions", "lab_usd_per_million_tokens"), "traces")

    def dollars(value, most: float):
        # business.yml's reader keeps a decimal as its text ("0.4").
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,4})?", value):
            value = float(value)
        return float(value) if not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value <= most else None

    traces_plans = traced.get("plans", {}) or {}
    if not isinstance(traces_plans, dict) or any(k not in ("claude-max", "chatgpt", "copilot") or dollars(v, 100_000) is None
                                                 for k, v in traces_plans.items()):
        raise ConfigError("`traces.plans` gives `claude-max`, `chatgpt` or `copilot` a monthly price in dollars")
    traces_plans = {k: dollars(v, 100_000) for k, v in traces_plans.items()}
    # Each subscription with its price and who pays it (ticket 638 follow-up):
    # `name: {plan, usd, payer}`, the payer `owner` or a company's slug. Use
    # stays one shared pool per plan; a plan's price is the sum of its
    # subscriptions'. Given in place of `plans`, never beside it.
    subs = traced.get("subscriptions", {}) or {}
    if subs and traced.get("plans"):
        raise ConfigError("`traces` takes `subscriptions` (each with its payer) or `plans`, not both")
    if not isinstance(subs, dict):
        raise ConfigError("`traces.subscriptions` maps a subscription's name to {plan, usd, payer}")
    traces_subscriptions = []
    for name, entry in subs.items():
        if (not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", str(name)) or not isinstance(entry, dict) or set(entry) != {"plan", "usd", "payer"}
                or entry["plan"] not in ("claude-max", "chatgpt", "copilot") or dollars(entry["usd"], 100_000) is None
                or not isinstance(entry["payer"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", entry["payer"])):
            raise ConfigError(f"`traces.subscriptions.{name}` is {{plan: claude-max|chatgpt|copilot, usd: <monthly dollars>, payer: owner or a company}}")
        traces_subscriptions.append({"name": str(name), "plan": entry["plan"], "usd": dollars(entry["usd"], 100_000), "payer": entry["payer"]})
    for sub in traces_subscriptions:
        traces_plans[sub["plan"]] = round(traces_plans.get(sub["plan"], 0.0) + sub["usd"], 2)
    traces_lab = dollars(traced.get("lab_usd_per_million_tokens", 0) or 0, 1000)
    if traces_lab is None:
        raise ConfigError("`traces.lab_usd_per_million_tokens` is dollars per million tokens, 0 to 1000")
    plan_section = data.get("plan", {}) or {}
    if not isinstance(plan_section, dict):
        raise ConfigError("`plan` must be a mapping")
    _unknown(plan_section, ("incremental", "incremental_skip", "incremental_pulls", "incremental_checks", "memory_trace"), "plan")
    plan_memory_trace = plan_section.get("memory_trace", False)
    if not isinstance(plan_memory_trace, bool):
        raise ConfigError("`plan.memory_trace` is true or false")
    plan_incremental_skip = plan_section.get("incremental_skip", []) or []
    skippable = ("issue_trust", "comments", "issue", "issue_events", "issue_edits", "pulls_for_branch", "pull", "pull_files", "pull_commits",
                 "check_runs", "statuses", "runs_for_sha")
    if not isinstance(plan_incremental_skip, list) or any(k not in skippable for k in plan_incremental_skip):
        raise ConfigError("`plan.incremental_skip` is a list of " + ", ".join(skippable))
    plan_incremental_pulls = plan_section.get("incremental_pulls", "shadow")
    if plan_incremental_pulls is False:
        plan_incremental_pulls = "off"
    if plan_incremental_pulls == "on":
        print('::warning::`plan.incremental_pulls: "on"` is read as "shadow": a pull request stops being mergeable with no event to say so, '
              "so an answer from memory could merge on an old yes.", file=sys.stderr)
        plan_incremental_pulls = "shadow"
    if plan_incremental_pulls not in ("off", "shadow"):
        raise ConfigError('`plan.incremental_pulls` is "off" or "shadow" (quoted: a bare off is not a word in this YAML)')
    plan_incremental_checks = plan_section.get("incremental_checks", "shadow")
    if plan_incremental_checks is False:
        plan_incremental_checks = "off"
    if plan_incremental_checks not in ("off", "shadow", "on"):
        raise ConfigError('`plan.incremental_checks` is "off", "shadow" or "on" (quoted: a bare off or on is not a word in this YAML)')
    plan_incremental = plan_section.get("incremental", "off")
    if plan_incremental is False:
        plan_incremental = "off"
    if plan_incremental not in ("off", "shadow", "on"):
        raise ConfigError('`plan.incremental` is "off", "shadow" or "on" (quoted: a bare off or on is not a word in this YAML)')
    caches = data.get("caches", {}) or {}
    if not isinstance(caches, dict):
        raise ConfigError("`caches` must be a mapping")
    _unknown(caches, ("front", "git_mirror"), "caches")
    cache_front = caches.get("front", "")
    if cache_front and (not isinstance(cache_front, str) or not re.fullmatch(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}/?", cache_front)):
        raise ConfigError("`caches.front` is the business's cache front inside the lab, http://<service>:<port>")
    git_mirror = caches.get("git_mirror", "") or ""
    if git_mirror and not gitmirror.base_of(git_mirror if isinstance(git_mirror, str) else ""):
        raise ConfigError("`caches.git_mirror` is the business's lab git mirror's read address, "
                          "http://git-mirror.git-mirror-<business>.svc.cluster.local:8080")
    traces_endpoint = traced.get("endpoint", "")
    if traces_endpoint and (not isinstance(traces_endpoint, str)
                            or not re.fullmatch(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?/?", traces_endpoint)):
        raise ConfigError("`traces.endpoint` must be the collector's address, http://host:port (OTLP over HTTP)")
    writers = data.get("writers", {}) or {}
    if not isinstance(writers, dict):
        raise ConfigError("`writers` must be a mapping")
    _unknown(writers, ("weights", "account_five_hour_pct", "account_week_pct", "account_pace_margin_pct", "gpt_reserve_pct", "second_try", "schedules_on_claude", "lanes",
                       "specialists", "outside"), "writers")
    weights = writers.get("weights", {"claude": 1, "gpt": 0}) or {}
    if not isinstance(weights, dict) or set(weights) - {"claude", "gpt"} or any(
            isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 100 for v in weights.values()):
        raise ConfigError("`writers.weights` gives `claude` and `gpt` whole-number shares from 0 to 100 (the lab's model writes only for its label or a lane that names it)")
    weights = {"claude": weights.get("claude", 1), "gpt": weights.get("gpt", 0)}
    if not sum(weights.values()):
        raise ConfigError("`writers.weights` must give some family a share")
    if weights["gpt"] and not work_gpt_model:
        raise ConfigError("`writers.weights` gives GPT a share, but this business has no `work_gpt`")
    shares = {}
    for key, default in (("account_five_hour_pct", 80), ("account_week_pct", 85)):
        value = writers.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
            raise ConfigError(f"`writers.{key}` must be a whole percentage from 1 to 100")
        shares[key] = value
    pace_margin = writers.get("account_pace_margin_pct", 5)
    if isinstance(pace_margin, bool) or not isinstance(pace_margin, int) or not 0 <= pace_margin <= 100:
        raise ConfigError("`writers.account_pace_margin_pct` must be a whole percentage from 0 to 100 (100: no pace line)")
    gpt_reserve = writers.get("gpt_reserve_pct", 0)
    if isinstance(gpt_reserve, bool) or not isinstance(gpt_reserve, int) or not 0 <= gpt_reserve <= 50:
        raise ConfigError("`writers.gpt_reserve_pct` must be a whole percentage from 0 to 50 (0: no reserve)")
    second_try = writers.get("second_try", "other_family")
    if second_try not in ("other_family", "important"):
        raise ConfigError("`writers.second_try` is other_family or important")
    lanes = parse_lanes(writers.get("lanes"), work_gpt_model, work_local_model)
    specialists = parse_specialists(writers.get("specialists"), agent_model, work_gpt_model, tuple(work_gpt.get("fallback_models") or ()), work_gpt_harness == "codex")
    # A founder's own agents, outside the lab (agentlib/outsidelane.py).
    try:
        outside = outsidelane.parse(writers.get("outside"), reserved=labels.values())
    except outsidelane.OutsideError as error:
        raise ConfigError(str(error)) from None
    schedules_on_claude = writers.get("schedules_on_claude", True)
    if not isinstance(schedules_on_claude, bool):
        raise ConfigError("`writers.schedules_on_claude` must be true or false")
    fix_rounds = data.get("fix_rounds", {}) or {}
    if not isinstance(fix_rounds, dict):
        raise ConfigError("`fix_rounds` must be a mapping")
    _unknown(fix_rounds, ("choose_from_tests", "while_findings_shrink"), "fix_rounds")
    choose_from_tests = fix_rounds.get("choose_from_tests", False)
    if not isinstance(choose_from_tests, bool):
        raise ConfigError("`fix_rounds.choose_from_tests` must be true or false")
    while_findings_shrink = fix_rounds.get("while_findings_shrink", False)
    if not isinstance(while_findings_shrink, bool):
        raise ConfigError("`fix_rounds.while_findings_shrink` must be true or false")
    environment = data.get("environment", {}) or {}
    if not isinstance(environment, dict):
        raise ConfigError("`environment` must be a mapping")
    _unknown(environment, ("lacks", "fixed_since"), "environment")
    lacks = environment.get("lacks", list(envfit.DEFAULT_LACKS))
    if not isinstance(lacks, list) or any(need not in envfit.NEEDS for need in lacks):
        raise ConfigError(f"`environment.lacks` is a list of: {', '.join(envfit.NEEDS)}")
    fixed_since = environment.get("fixed_since", "")
    fixed_at = None
    if fixed_since:
        try:
            fixed_at = datetime.fromisoformat(str(fixed_since).replace("Z", "+00:00"))
        except ValueError as error:
            raise ConfigError("`environment.fixed_since` is a time like 2026-12-03T18:00:00Z") from error
        if fixed_at.tzinfo is None:
            raise ConfigError("`environment.fixed_since` needs its time zone (end it in Z)")
    merge_method = data.get("merge_method", "squash")
    if merge_method not in MERGE_METHODS:
        raise ConfigError(f"`merge_method` must be one of {', '.join(MERGE_METHODS)}")

    commits = data.get("commits", {})
    if not isinstance(commits, dict):
        raise ConfigError("`commits` must be a mapping")
    _unknown(commits, ("attribution",), "commits")
    commit_attribution = commits.get("attribution", True)
    if not isinstance(commit_attribution, bool):
        raise ConfigError("`commits.attribution` must be true or false")

    # What silence means for GitHub's tick (docs/security.md, "Whose tick counts").
    github_tick = data.get("github_tick", TICK_COUNTS)
    if github_tick not in (TICK_COUNTS, TICK_ASKS):
        raise ConfigError(f"`github_tick` must be `{TICK_COUNTS}` (it acts unless the account broker says no) or `{TICK_ASKS}` (it acts only on a clear yes)")
    # When a run may edit an existing test, judged by the test reviewer (agentlib/testreview.py): `behaviour`, only when the ticket's
    # "Done when" names a behaviour change by its words; `judged`, whenever it has a "Done when".
    existing_tests = data.get("existing_tests", "behaviour")
    if existing_tests not in ("behaviour", "judged"):
        raise ConfigError("`existing_tests` must be one of behaviour, judged")

    # Which ticket is next (agentlib/workorder.py): `ranked`, or `before`, the two orders of before 2026-12-17.
    work_order = data.get("work_order", workorder.RANKED)
    if work_order not in workorder.CHOICES:
        raise ConfigError(f"`work_order` must be one of {', '.join(workorder.CHOICES)}")
    try:
        filing = filing_mod.parse(data.get("filing"))
    except filing_mod.FilingError as error:
        raise ConfigError(str(error)) from None

    # What a ticket is worth for its size (agentlib/worth.py): `unused`, `trial` (written down beside what started), or `decides`.
    worth = data.get("worth", worth_mod.OFF)
    if isinstance(worth, bool):
        worth = worth_mod.ON if worth else worth_mod.OFF
    if worth not in worth_mod.CHOICES:
        raise ConfigError(f"`worth` must be one of {', '.join(worth_mod.CHOICES)}")

    # The companies' shares of the shared plans (agentlib/worth.py `yields`; research 1.4): `unused`, `trial`
    # (the tick's log says whose turn it is), or `decides` (over its share, while another company has work
    # waiting, this one starts nothing new on the shared Claude plans). `share` is its part, in percent.
    company_shares = data.get("shares", worth_mod.OFF)
    if isinstance(company_shares, bool):
        company_shares = worth_mod.ON if company_shares else worth_mod.OFF
    if company_shares not in worth_mod.CHOICES:
        raise ConfigError(f"`shares` must be one of {', '.join(worth_mod.CHOICES)}")
    share_pct = data.get("share", 50)
    if not isinstance(share_pct, int) or isinstance(share_pct, bool) or not 1 <= share_pct <= 99:
        raise ConfigError("`share` is this company's part of the shared plans, a whole percent from 1 to 99")
    # While worth decides: until this day, each start's line says what the order before worth would have started.
    compare_until = data.get("worth_compare_until", "")
    if compare_until != "" and not (isinstance(compare_until, str) and re.fullmatch(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]", compare_until)):
        raise ConfigError("`worth_compare_until` is a day, \"YYYY-MM-DD\" in quotes")

    style = data.get("ticket_style", {})
    if not isinstance(style, dict):
        raise ConfigError("`ticket_style` must be a mapping")
    _unknown(style, ("enforce",), "ticket_style")
    ticket_style_enforce = style.get("enforce", False)
    if not isinstance(ticket_style_enforce, bool):
        raise ConfigError("`ticket_style.enforce` must be true or false")

    try:
        org_pr_rule = orgrule.parse(data.get(orgrule.KEY))
    except orgrule.RuleError as error:
        raise ConfigError(str(error)) from None

    # `builders` (docs/how-it-works.md, "Builders' pull requests"): read here,
    # its module imported late (it imports prompts, which imports this one).
    from . import builderprs
    try:
        builders = builderprs.parse(data.get("builders"))
    except ValueError as error:
        raise ConfigError(str(error)) from None
    if builders is not None:
        if bot_login in builders.logins or any(login.lower() in {a.lower() for a in actors} for login in builders.logins):
            raise ConfigError("`builders.logins` are builders' own accounts: never the bot, never a person in `allowed_actors`")
    from . import releaseprs
    try:
        release_prs = releaseprs.parse(data.get("release_prs"))
    except ValueError as error:
        raise ConfigError(str(error)) from None
    if release_prs is not None and (bot_login in release_prs.logins or any(login.lower() in {a.lower() for a in actors} for login in release_prs.logins)):
        raise ConfigError("`release_prs.logins` are release accounts: never the bot, never a person in `allowed_actors`")

    guard = data.get("public_guard", {})
    if not isinstance(guard, dict):
        raise ConfigError("`public_guard` must be a mapping")
    _unknown(guard, ("terms", "patterns", "sites", "compare_code", "engine_copies"), "public_guard")
    public_terms, public_patterns = guard.get("terms", []), guard.get("patterns", [])
    public_sites = guard.get("sites", [])
    if not isinstance(public_sites, list) or len(public_sites) > 20 or not all(isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", t) for t in public_sites):
        raise ConfigError("`public_guard.sites` must be a list of up to 20 repository names")
    compare_code, engine_copies = guard.get("compare_code", False), guard.get("engine_copies", [])
    if not isinstance(compare_code, bool):
        raise ConfigError("`public_guard.compare_code` must be true or false")
    if not isinstance(engine_copies, list) or len(engine_copies) > 20 or not all(isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", t) for t in engine_copies):
        raise ConfigError("`public_guard.engine_copies` must be a list of up to 20 repository names")
    if not isinstance(public_terms, list) or len(public_terms) > 200 or not all(isinstance(t, str) and 2 <= len(t.strip()) <= 80 for t in public_terms):
        raise ConfigError("`public_guard.terms` must be a list of up to 200 words or phrases of 2 to 80 characters")
    if not isinstance(public_patterns, list) or len(public_patterns) > 50 or not all(isinstance(t, str) and 1 <= len(t) <= 300 for t in public_patterns):
        raise ConfigError("`public_guard.patterns` must be a list of up to 50 regular expressions")
    for number, pattern in enumerate(public_patterns):
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(f"`public_guard.patterns[{number}]` is not a regular expression: {error}") from None

    wording = data.get("public_words", {}) or {}
    if not isinstance(wording, dict):
        raise ConfigError("`public_words` must be a mapping")
    _unknown(wording, ("sites", "start", "reader"), "public_words")
    public_words, sites = {}, wording.get("sites", {}) or {}
    if not isinstance(sites, dict) or len(sites) > 20:
        raise ConfigError("`public_words.sites` must be a mapping of at most 20 repositories")
    for name, site in sites.items():
        if not isinstance(site, dict) or not NAME_RE.match(str(name)):
            raise ConfigError("`public_words.sites` maps a repository's name to its `paths` and `always`")
        _unknown(site, ("paths", "always"), f"public_words.sites.{name}")
        for key in ("paths", "always"):
            if not isinstance(site.get(key, []), list) or len(site.get(key, [])) > 40 or not all(isinstance(g, str) and globs.valid(g) for g in site.get(key, [])):
                raise ConfigError(f"`public_words.sites.{name}.{key}` must be a list of at most 40 path patterns")
        public_words[str(name)] = {"paths": tuple(site.get("paths", [])), "always": tuple(site.get("always", []))}
    if not isinstance(wording.get("start", True), bool):
        raise ConfigError("`public_words.start` is true or false")
    if wording.get("reader", "beside") not in ("beside", "decides"):
        raise ConfigError("`public_words.reader` is `beside` or `decides`")

    reads = data.get("read_sources", {}) or {}
    if not isinstance(reads, dict):
        raise ConfigError("`read_sources` must be a mapping")
    _unknown(reads, ("canon",), "read_sources")
    read_canon = reads.get("canon", [])
    from . import task as tasks  # here: task.py's own imports never reach this module
    if (not isinstance(read_canon, list) or len(read_canon) > tasks.MAX_READS
            or not all(isinstance(t, str) and tasks.parse_source(t) and not tasks.parse_source(t).number for t in read_canon)):
        raise ConfigError(f"`read_sources.canon` must be a list of up to {tasks.MAX_READS} files, each `repo:path` with an optional `@ref` and `#section`")

    live = data.get("sessions", {})
    if not isinstance(live, dict):
        raise ConfigError("`sessions` must be a mapping")
    _unknown(live, ("transcript", "secret_patterns", "steer", "orders", "wheel", "schedule_edits", "forge", "run_words"), "sessions")
    forge = live.get("forge", {}) or {}
    if not isinstance(forge, dict):
        raise ConfigError("`sessions.forge` must be a mapping: {web: https://<the lab forge>, readers: owners | members, people: {<GitHub login>: <account number>}}")
    _unknown(forge, ("web", "readers", "people"), "sessions.forge")
    sessions_forge_web = forge.get("web", "")
    if sessions_forge_web and not (isinstance(sessions_forge_web, str) and FORGE_WEB_RE.fullmatch(sessions_forge_web.rstrip("/"))):
        raise ConfigError("`sessions.forge.web` must be the lab forge's https address, like https://forge.example.com")
    sessions_forge_readers = forge.get("readers", "owners")
    if sessions_forge_readers not in ("owners", "members"):
        raise ConfigError("`sessions.forge.readers` must be `owners` or `members`")
    named = forge.get("people", {}) or {}
    if (not isinstance(named, dict) or not all(isinstance(login, str) and _LOGIN_RE.fullmatch(login) and type(number) is int and number > 0 for login, number in named.items())
            or len(set(named.values())) != len(named) or len({login.lower() for login in named}) != len(named)):
        raise ConfigError("`sessions.forge.people` must give each GitHub login the number of its one account on the lab forge")
    sessions_wheel = live.get("wheel", False)
    if not isinstance(sessions_wheel, bool):
        raise ConfigError("`sessions.wheel` must be true or false")
    sessions_orders = live.get("orders", False)
    if not isinstance(sessions_orders, bool):
        raise ConfigError("`sessions.orders` must be true or false")
    if sessions_wheel and not sessions_orders:
        raise ConfigError("`sessions.wheel` needs `sessions.orders: true`: the wheel holds the ghost with the orders' hold")
    sessions_schedule_edits = live.get("schedule_edits", False)
    if not isinstance(sessions_schedule_edits, bool):
        raise ConfigError("`sessions.schedule_edits` must be true or false")
    sessions_steer = live.get("steer", False)
    if not isinstance(sessions_steer, bool):
        raise ConfigError("`sessions.steer` must be true or false")
    if not isinstance(live.get("run_words", False), bool):
        raise ConfigError("`sessions.run_words` must be true or false")
    sessions_transcript = live.get("transcript", False)
    if not isinstance(sessions_transcript, bool):
        raise ConfigError("`sessions.transcript` must be true or false")
    secret_patterns = live.get("secret_patterns", [])
    if not isinstance(secret_patterns, list) or len(secret_patterns) > 50 or not all(isinstance(t, str) and 1 <= len(t) <= 300 for t in secret_patterns):
        raise ConfigError("`sessions.secret_patterns` must be a list of up to 50 regular expressions")
    for number, pattern in enumerate(secret_patterns):
        try:
            if re.compile(pattern).search(""):
                raise ConfigError(f"`sessions.secret_patterns[{number}]` matches empty text, which would scrub everything")
        except re.error as error:
            raise ConfigError(f"`sessions.secret_patterns[{number}]` is not a regular expression: {error}") from None

    # The business's own names (docs/lead.md, "Questions for the founders"):
    # its products, plans and features, which the store's name screen keeps
    # whole in a founder question ("Studio Max" is a plan, not a person).
    own_names = data.get("own_names", []) or []
    if (not isinstance(own_names, list) or len(own_names) > MAX_OWN_NAMES
            or not all(isinstance(n, str) and _OWN_NAME_RE.fullmatch(n.strip()) for n in own_names)
            or len({" ".join(n.split()).casefold() for n in own_names}) != len(own_names)):
        raise ConfigError(f"`own_names` must be a list of up to {MAX_OWN_NAMES} distinct names, each 1 to 60 letters, digits, spaces, "
                          "`.`, `&`, `'`, `+` or `-`")
    # The tracker accounts that are the business's own systems (docs/lead.md,
    # "The item's title"): user ids, as `hub.mirror.trusted_authors` names them.
    system_accounts = data.get("system_accounts", []) or []
    if (not isinstance(system_accounts, list) or len(system_accounts) > 20 or len(set(map(str, system_accounts))) != len(system_accounts)
            or not all(isinstance(a, str) and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", a) for a in system_accounts)):
        raise ConfigError("`system_accounts` must be a list of at most 20 distinct tracker user ids (lowercase UUIDs)")
    # Figures a founder question quotes that have a live source (docs/lead.md,
    # "Figures in a question"): each word as the tickets write it (`MRR`),
    # the admin read that holds it now (one the lab marks `lead: true`), the
    # field of its answer (a dotted path), other words for it, and whether
    # the field holds cents (`unit: cents`) or the figure's own unit.
    figures_in = data.get("figures", {}) or {}
    if not isinstance(figures_in, dict) or len(figures_in) > MAX_FIGURES:
        raise ConfigError(f"`figures` must be a mapping of at most {MAX_FIGURES} words to {{read, field, words?, unit?}}")
    figures: dict = {}
    for word, spec in figures_in.items():
        if not _FIGURE_WORD_RE.fullmatch(str(word)) or not isinstance(spec, dict):
            raise ConfigError(f"`figures.{word}` must be a short word (letters, digits, spaces, `-`) mapped to {{read, field, words?}}")
        _unknown(spec, ("read", "field", "words", "unit", "label", "cost_of_revenue", "never_compare_with"), f"figures.{word}")
        read, path, words, unit = spec.get("read"), spec.get("field"), spec.get("words", []) or [], spec.get("unit", "whole")
        label, cost, apart = spec.get("label", ""), spec.get("cost_of_revenue", False), spec.get("never_compare_with", []) or []
        if label != "" and (not isinstance(label, str) or not _FIGURE_LABEL_RE.fullmatch(label)):
            raise ConfigError(f"`figures.{word}.label` must be one line of plain words (letters, digits, spaces and , . ; : ( ) & ' % / + -), "
                              "at most 160 characters")
        if not isinstance(cost, bool):
            raise ConfigError(f"`figures.{word}.cost_of_revenue` must be true or false")
        if not isinstance(apart, list) or not all(isinstance(w, str) and _FIGURE_WORD_RE.fullmatch(w) for w in apart):
            raise ConfigError(f"`figures.{word}.never_compare_with` must be a list of the other figures' words")
        if unit not in ("whole", "cents"):
            raise ConfigError(f"`figures.{word}.unit` must be `whole` (the default) or `cents` (the field holds hundredths)")
        if not isinstance(read, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", read):
            raise ConfigError(f"`figures.{word}.read` must name one of the business's admin reads")
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,40}(?:\.[A-Za-z0-9_]{1,40}){0,5}", path):
            raise ConfigError(f"`figures.{word}.field` must be a dotted path into the read's answer (`totals.mrr`)")
        if not isinstance(words, list) or len(words) > 5 or not all(isinstance(w, str) and _FIGURE_WORD_RE.fullmatch(w) for w in words):
            raise ConfigError(f"`figures.{word}.words` must be a list of up to 5 other words for it")
        figures[str(word)] = {"read": read, "field": path, "words": [str(w) for w in words], "unit": unit, "label": label,
                              "cost_of_revenue": cost, "never_compare_with": [str(w) for w in apart]}
    for word, spec in figures.items():
        # Never put beside another figure as a gap, margin, burn or break-even: both ways, and only figures it has.
        for other in spec["never_compare_with"]:
            if other not in figures or other == word:
                raise ConfigError(f"`figures.{word}.never_compare_with` names `{other}`, which is not another of `figures`")
            if word not in figures[other]["never_compare_with"]:
                figures[other]["never_compare_with"].append(word)

    accounts = data.get("accounts", {})
    if not isinstance(accounts, dict):
        raise ConfigError("`accounts` must be a mapping")
    _unknown(accounts, ("source", "sign_in_command"), "accounts")
    accounts_source = accounts.get("source", "broker")
    if accounts_source not in ACCOUNT_SOURCES:
        raise ConfigError(f"`accounts.source` must be one of {', '.join(ACCOUNT_SOURCES)}")
    # The owner's one command that signs a Claude account in again; `{n}` is
    # the account's number (the shift doctor's `signed_out` card).
    accounts_sign_in_command = accounts.get("sign_in_command", "")
    if accounts_sign_in_command and (not isinstance(accounts_sign_in_command, str) or accounts_sign_in_command.count("{n}") != 1
                                     or not _ACCOUNT_SIGN_IN_RE.fullmatch(accounts_sign_in_command.replace("{n}", "1"))):
        raise ConfigError("`accounts.sign_in_command` is a command line of plain words with `{n}` for the account's number, "
                          "such as `mycli connect claude --rotate {n}`")

    # The event bus (docs/events.md): its sources are the lab's registry;
    # here only whether the heartbeat waits on the bell for them.
    events = data.get("events", {})
    if not isinstance(events, dict):
        raise ConfigError("`events` must be a mapping")
    _unknown(events, ("early_tick", "app"), "events")
    events_early_tick = events.get("early_tick", False)
    if not isinstance(events_early_tick, bool):
        raise ConfigError("`events.early_tick` must be true or false")
    ledger_sources = data.get("ledger_sources") or {}
    if not isinstance(ledger_sources, dict):
        raise ConfigError("`ledger_sources` must be a mapping")
    from . import ledgersource, ledgerstore       # here: they read the markers' module, which reads this one
    for name, where in ledger_sources.items():
        if name not in ledgerstore.MOVABLE:
            raise ConfigError(f"`ledger_sources` names no ledger that may move: {str(name)[:40]} (agentlib/ledgerstore.py MOVABLE)")
        if where not in ("github", "dual", "store"):
            raise ConfigError(f"`ledger_sources.{name}` is github, dual or store")
        if where == "store" and name not in ledgersource.STORE_READY and not (name in ledgersource.STORE_READY_ON_THE_FORGE and _runs_on_the_forge(control_repo, homes)):
            raise ConfigError(f"`ledger_sources.{name}` can't be store yet: not every job that writes this ledger can reach the store "
                              "(agentlib/ledgersource.py STORE_READY)")
    events_app = events.get("app", "")
    if events_app != "" and not (isinstance(events_app, str) and _LOGIN_RE.match(events_app) and events_app.endswith("[bot]")):
        raise ConfigError("`events.app` is the events App's bot login, such as \"example-lab-events[bot]\"")
    if events_app and events_app == bot_login:
        raise ConfigError("`events.app` is the events App, not the agents' own App (`bot_login`)")
    merge_queue = data.get("merge_queue", {})
    if not isinstance(merge_queue, dict):
        raise ConfigError("`merge_queue` must be a mapping")
    _unknown(merge_queue, ("app",), "merge_queue")
    merge_queue_app = merge_queue.get("app", "")
    if merge_queue_app != "" and not (isinstance(merge_queue_app, str) and _LOGIN_RE.match(merge_queue_app) and merge_queue_app.endswith("[bot]")):
        raise ConfigError("`merge_queue.app` is the merge queue App's bot login, such as \"example-merge-queue[bot]\"")
    if merge_queue_app and merge_queue_app == bot_login:
        raise ConfigError("`merge_queue.app` is the merge queue's App, not the agents' own App (`bot_login`)")

    # Where else work comes from (docs/tickets.md). Absent: nowhere else.
    tickets = data.get("tickets", {})
    if not isinstance(tickets, dict):
        raise ConfigError("`tickets` must be a mapping")
    _unknown(tickets, tuple(TRACKERS), "tickets")
    trackers = {kind: _tracker(tickets.get(kind), kind, roster, limits["max_parallel_work"]) for kind in TRACKERS}
    if accounts_source != "broker":
        # A tracker's token is with the account broker and nowhere at
        # GitHub: without the broker there is no way to it, and the block is
        # read by nothing (as policy.yml is then).
        trackers = {kind: None for kind in TRACKERS}

    people = _people(data.get("people", {}))
    # The business's internal ghost workspace (docs/hub.md); with the broker only.
    hub = _hub(data.get("hub"), trackers) if accounts_source == "broker" else None
    system_work = _system_work(data.get("system_work"), trackers)

    timezone = _match(_need(data, "timezone", str), re.compile(r"^[A-Za-z0-9_+./-]{1,64}$"), "`timezone`")
    if need_timezone:
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError, OSError) as error:
            raise ConfigError(
                f"`timezone` {timezone!r} is unknown here (is the tzdata package installed?)"
            ) from error

    for key in ("skip_archived", "skip_forks"):
        if key in data and not isinstance(data[key], bool):
            raise ConfigError(f"`{key}` must be true or false")

    return Config(
        business=business,
        org=org,
        control_repo=control_repo,
        bot_login=bot_login,
        allowed_actors=tuple(actors),
        lane=lane,
        public_runner=public,
        shell_sets=shell_sets,
        exclude_repos=tuple(excludes),
        skip_archived=data.get("skip_archived", True),
        skip_forks=data.get("skip_forks", True),
        labels=dict(labels),
        limits=limits,
        include_public=include_public,
        open_web=open_web,
        company_reads=company_reads,
        control_repo_mode=control_repo_mode,
        trial_repos=tuple(trial_repos),
        trial_starters=tuple(trial_starters),
        ghost_trials=ghost_trials,
        trial_wait_minutes=trial_wait,
        forge_runs=_forge_runs(data.get("forge_runs"), accounts_source),
        review_gateway_url=gateway.rstrip("/"),
        review_prefilter_model=prefilter_model,
        review_first_pass_model=first_pass_model,
        review_gate_model=gate_model,
        review_gate_fallback_models=tuple(fallbacks),
        review_gpt_gate=gpt_gate,
        review_gpt_gate_daily=gpt_gate_daily,
        review_second_not_writer=second_not_writer,
        review_lab_at_once=lab_at_once,
        review_lab_thinking_budget=thinking,
        review_gated_merge=gated_merge,
        review_person_merges=person_merges,
        review_model_families=dict(model_families),
        review_vision_model=vision_model,
        review_vision_api=vision_api,
        review_vision_family=vision_family,
        review_vision_fallback_models=tuple(vision_fallbacks),
        review_second=second,
        review_second_models=tuple(second_models),
        review_lists=lists_digest(gate_model, *fallbacks, "", prefilter_model, gpt_gate, gpt_gate_daily, "", *second_models, "", vision_model, *vision_fallbacks),
        review_trial_models=tuple(trial_models),
        review_plan_second_model=plan_second,
        high_risk_paths=tuple(high_risk),
        review_second_skips_plain=second_skips_plain,
        review_one_review_first=one_review_first,
        agent_model=agent_model,
        work_gpt_model=work_gpt_model,
        work_gpt_fallback_models=tuple(writer_fallbacks),
        work_gpt_merge=work_gpt_merge,
        work_gpt_claude_wait_minutes=claude_wait,
        work_gpt_harness=work_gpt_harness,
        work_local_model=work_local_model,
        work_local_merge=work_local_merge,
        work_local_context_tokens=work_local_context,
        work_local_layer=work_local_layer,
        work_local_loop_guard=work_local_loop_guard,
        work_local_max_running=work_local_max_running,
        work_local_when_out="when_plans_out" in work_local,
        work_local_out_skip_labels=out_skip["skip_labels"],
        work_local_out_skip_lanes=out_skip["skip_lanes"],
        work_local_out_trial_routes=tuple(trial_routes),
        work_scout_model=work_scout_model,
        work_local_quick_first=quick_first,
        writers_weights=weights,
        writers_account_five_hour_pct=shares["account_five_hour_pct"],
        writers_account_week_pct=shares["account_week_pct"],
        writers_account_pace_margin_pct=pace_margin,
        writers_gpt_reserve_pct=gpt_reserve,
        writers_second_try=second_try,
        writers_schedules_on_claude=schedules_on_claude,
        fix_rounds_choose_from_tests=choose_from_tests,
        fix_rounds_while_findings_shrink=while_findings_shrink,
        writers_lanes=lanes,
        writers_specialists=specialists,
        writers_outside=outside,
        environment_lacks=tuple(lacks),
        environment_fixed_since=fixed_at,
        work_gpt_claude_labels=work_gpt_claude_for["labels"],
        work_gpt_claude_words=work_gpt_claude_for["words"],
        schedule_model=schedule_model,
        forge_schedules=forge_schedules,
        schedule_local_model=local_model,
        schedule_search_url=search_url,
        schedule_structure_model=structure_model,
        schedule_gateway_model=gateway_model,
        schedule_gateway_fallback_models=tuple(gateway_fallbacks),
        copilot_on=copilot_on,
        gemini_on=gemini_on,
        gemini_monthly_cap_usd=float(gemini_cap),
        gemini_warn_pct=gemini_warn,
        gemini_fallback_pct=gemini_fallback,
        traces_endpoint=(traces_endpoint or "").rstrip("/"),
        cache_front=(cache_front or "").rstrip("/"),
        plan_incremental=plan_incremental,
        plan_incremental_skip=tuple(plan_incremental_skip),
        plan_incremental_pulls=plan_incremental_pulls,
        plan_incremental_checks=plan_incremental_checks,
        plan_memory_trace=plan_memory_trace,
        git_mirror=gitmirror.base_of(git_mirror) or "",
        traces_plans=traces_plans,
        traces_subscriptions=tuple(traces_subscriptions),
        traces_lab_usd_per_million=traces_lab,
        copilot_plan_credits=copilot_plan,
        copilot_owner_credits=copilot_owner,
        copilot_shared_with=dict(copilot_shared),
        copilot_engine_monthly_credits=copilot_engine,
        schedule_context_tokens=fits["context_tokens"],
        schedule_gateway_context_tokens=fits["gateway_context_tokens"],
        schedule_chars_per_token_tenths=fits["chars_per_token_tenths"],
        schedule_pack_tokens=fits["pack_tokens"],
        merge_method=merge_method,
        commit_attribution=commit_attribution,
        org_pr_rule=org_pr_rule,
        builders=builders,
        release_prs=release_prs,
        filing=filing,
        ticket_style_enforce=ticket_style_enforce,
        existing_tests_judged=existing_tests == "judged",
        work_order=work_order,
        github_tick=github_tick,
        worth=worth,
        shares=company_shares,
        share_pct=share_pct,
        worth_compare_until=compare_until,
        public_terms=tuple(t.strip() for t in public_terms),
        public_patterns=tuple(public_patterns),
        public_sites=tuple(t.lower() for t in public_sites),
        public_compare_code=compare_code,
        public_engine_copies=tuple(t.lower() for t in engine_copies),
        public_words=public_words,
        public_words_start=wording.get("start", True),
        public_words_reader=wording.get("reader", "beside"),
        read_canon=tuple(t.strip() for t in read_canon),
        own_names=tuple(" ".join(n.split()) for n in own_names),
        system_accounts=tuple(system_accounts),
        figures=figures,
        sessions_transcript=sessions_transcript,
        sessions_secret_patterns=tuple(secret_patterns),
        sessions_steer=sessions_steer,
        sessions_run_words=live.get("run_words", False),
        sessions_orders=sessions_orders,
        sessions_wheel=sessions_wheel,
        sessions_forge_web=(sessions_forge_web or "").rstrip("/"),
        sessions_forge_readers=sessions_forge_readers,
        sessions_forge_people={number: login for login, number in named.items()},
        sessions_schedule_edits=sessions_schedule_edits,
        timezone=timezone,
        accounts_source=accounts_source,
        accounts_sign_in_command=accounts_sign_in_command,
        events_early_tick=events_early_tick,
        ledger_sources=ledger_sources,
        events_app=events_app,
        merge_queue_app=merge_queue_app,
        plane=trackers["plane"],
        linear=trackers["linear"],
        people=people,
        hub=hub,
        system_work=system_work,
    )


# ------------------------------------------------------------------ ghosts.yml
#
# Which ghost of the cast ("Builder · Max") wears each session: the
# business's mapping beside business.yml (docs/ghosts.md). Optional: without
# the file the cast's defaults apply. Strict like business.yml, and every id
# it names must be in the cast (ghosts/cast.json): an id that is not there is
# refused, so no mapping can put anyone else on a shift.

# The lab forge's web address (business.yml `sessions.forge.web`, or the repository variable AGENT_FORGE_WEB).
FORGE_WEB_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
GHOST_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
GHOST_ROLE_RE = re.compile(r"^[a-z][a-z_]{0,39}$")
GHOST_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
GHOST_POOLS = ("rotate", "pinned-only")
GHOST_REVIEW_SEATS = ("gate", "second")
# What a ticket needs -> the role of the cast whose ghost does it (docs/ghosts.md,
# "Who gets which ghost"). The kinds are the lead's task kinds (lead/sizing.py) and
# the needs agentlib/ghosts.py `need_of` reads from a ticket's words. A kind with
# no role here (fix, feature, chore) is the Builder's (`coder`). ghosts.yml
# `kind_roles` adds to these or changes one (`docs: coder` gives docs back to the Builder).
GHOST_KIND_ROLES = {"docs": "writer", "test": "tester", "design": "designer", "media": "designer", "research": "researcher", "ops": "ops",
                    "security": "security", "ci": "ci_doctor", "release": "release", "analysis": "analyst", "architecture": "architect",
                    "planning": "planner", "verify": "verifier", "scout": "scout", "art": "artist", "archive": "archivist"}
GHOST_WORK_ROLES = ("coder", "tester", "ci_doctor")
_SCHEDULE_PIN_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")


@dataclass(frozen=True)
class GhostSettings:
    """`ghosts.yml`. `pins` are keyed `review/gate`, `review/second` and
    `schedule/<id>`; `roles` narrow a fleet role to listed ids; `kind_roles`
    map the lead's task kind to a role (default `coder`)."""
    roster: str = "public"
    lead: str = "vector"
    pins: dict = field(default_factory=dict)
    roles: dict = field(default_factory=dict)
    kind_roles: dict = field(default_factory=lambda: dict(GHOST_KIND_ROLES))
    pool: str = "rotate"
    exclude: tuple = ()
    # The roles whose ghosts write code (docs/ghosts.md): an item assigned in
    # the tracker to a ghost of another role never starts a work run.
    work_roles: tuple = tuple(dict.fromkeys([*GHOST_WORK_ROLES, *GHOST_KIND_ROLES.values()]))
    # This business's own character names for ghosts of the cast ({id: name}); the job stays.
    names: dict = field(default_factory=dict)


GHOST_NAME_RE = re.compile(r"^[A-Z][A-Za-z'-]{0,23}$")


def parse_ghosts(text: str | None, known: dict) -> GhostSettings:
    """`ghosts.yml` against the identity index (`known`: {id: entry}, each
    entry with its `role`). None or empty text: the public defaults."""
    data = {}
    if text is not None and text.strip():
        try:
            data = miniyaml.loads(text)
        except miniyaml.YamlError as error:
            raise ConfigError(f"ghosts.yml: {error}") from error
    _unknown(data, ("roster", "lead", "pins", "roles", "kind_roles", "pool", "exclude", "work_roles", "names"), "ghosts.yml")

    def ghost(value, where: str) -> str:
        if not isinstance(value, str) or not GHOST_ID_RE.match(value):
            raise ConfigError(f"ghosts.yml: {where} is not a ghost id: {value!r}")
        if value not in known:
            raise ConfigError(f"ghosts.yml: {where} names `{value}`, which is not a ghost of the cast (ghosts/cast.json)")
        return value

    roster = data.get("roster", "public")
    if roster != "public":
        # A tenant's own roster comes with its own index; only the public one
        # is known here.
        raise ConfigError("ghosts.yml: `roster` must be `public` (the cast, the only one this repository holds)")
    lead = ghost(data.get("lead", "vector"), "`lead`")
    if "lead" not in ((known[lead] or {}).get("roles") or ((known[lead] or {}).get("role"),)):
        raise ConfigError(f"ghosts.yml: `lead` is `{lead}`, whose job in the cast is not the lead's")

    def not_lead(value: str, where: str) -> str:
        if value == lead:
            raise ConfigError(f"ghosts.yml: {where} names the lead `{lead}`, who runs the shift and is never put on a session")
        return value

    pins: dict[str, str] = {}
    pins_in = data.get("pins", {})
    if not isinstance(pins_in, dict):
        raise ConfigError("ghosts.yml: `pins` must be a mapping")
    _unknown(pins_in, ("review", "schedule"), "ghosts.yml pins")
    review = pins_in.get("review", {})
    if not isinstance(review, dict):
        raise ConfigError("ghosts.yml: `pins.review` must be a mapping")
    _unknown(review, GHOST_REVIEW_SEATS, "ghosts.yml pins.review")
    for seat, value in review.items():
        pins[f"review/{seat}"] = not_lead(ghost(value, f"`pins.review.{seat}`"), f"`pins.review.{seat}`")
    if pins.get("review/gate") and pins.get("review/gate") == pins.get("review/second"):
        raise ConfigError("ghosts.yml: `pins.review.gate` and `pins.review.second` must be two different ghosts")
    scheduled = pins_in.get("schedule", {})
    if not isinstance(scheduled, dict):
        raise ConfigError("ghosts.yml: `pins.schedule` must be a mapping of schedule ids to ghosts")
    for schedule_id, value in scheduled.items():
        if not _SCHEDULE_PIN_RE.match(schedule_id):
            raise ConfigError(f"ghosts.yml: `pins.schedule.{schedule_id}` is not a schedule id")
        pins[f"schedule/{schedule_id}"] = not_lead(ghost(value, f"`pins.schedule.{schedule_id}`"), f"`pins.schedule.{schedule_id}`")

    roles: dict[str, tuple] = {}
    roles_in = data.get("roles", {})
    if not isinstance(roles_in, dict):
        raise ConfigError("ghosts.yml: `roles` must be a mapping of roles to lists of ghosts")
    for role, ids in roles_in.items():
        if not GHOST_ROLE_RE.match(role) or role == "lead":
            raise ConfigError(f"ghosts.yml: `roles.{role}` is not a role a session can have")
        if not isinstance(ids, list) or not ids:
            raise ConfigError(f"ghosts.yml: `roles.{role}` must be a list of one or more ghosts")
        listed = tuple(not_lead(ghost(value, f"an entry of `roles.{role}`"), f"`roles.{role}`") for value in ids)
        if len(set(listed)) != len(listed):
            raise ConfigError(f"ghosts.yml: `roles.{role}` names a ghost twice")
        roles[role] = listed

    kind_roles: dict[str, str] = dict(GHOST_KIND_ROLES)
    kinds_in = data.get("kind_roles", {})
    if not isinstance(kinds_in, dict):
        raise ConfigError("ghosts.yml: `kind_roles` must be a mapping of task kinds to roles")
    for kind, role in kinds_in.items():
        if not GHOST_KIND_RE.match(kind):
            raise ConfigError(f"ghosts.yml: `kind_roles.{kind}` is not a task kind")
        if not isinstance(role, str) or not GHOST_ROLE_RE.match(role) or role == "lead":
            raise ConfigError(f"ghosts.yml: `kind_roles.{kind}` must name a role")
        kind_roles[kind] = role

    pool = data.get("pool", "rotate")
    if pool not in GHOST_POOLS:
        raise ConfigError(f"ghosts.yml: `pool` must be one of {', '.join(GHOST_POOLS)}")
    exclude_in = data.get("exclude", [])
    if not isinstance(exclude_in, list):
        raise ConfigError("ghosts.yml: `exclude` must be a list of ghosts")
    exclude = tuple(not_lead(ghost(value, "an entry of `exclude`"), "`exclude`") for value in exclude_in)
    for key, value in pins.items():
        if value in exclude:
            raise ConfigError(f"ghosts.yml: `{value}` is pinned ({key}) and excluded at once")
    for role, ids in roles.items():
        if set(ids) <= set(exclude):
            raise ConfigError(f"ghosts.yml: every ghost of `roles.{role}` is excluded")
    work_in = data.get("work_roles", list(GHOST_WORK_ROLES))
    if not isinstance(work_in, list) or not work_in or len(work_in) > 20:
        raise ConfigError("ghosts.yml: `work_roles` must be a list of one to twenty roles")
    for role in work_in:
        if not isinstance(role, str) or not GHOST_ROLE_RE.match(role) or role == "lead":
            raise ConfigError(f"ghosts.yml: `work_roles` names {role!r}, which is not a role that can write code (the lead never does)")
    # A role a ticket's kind maps to writes code too.
    work_roles = tuple(dict.fromkeys([*work_in, *kind_roles.values()]))
    names_in = data.get("names", {})
    if not isinstance(names_in, dict):
        raise ConfigError("ghosts.yml: `names` must be a mapping of ghosts to character names")
    names: dict[str, str] = {}
    for ghost_id, name in names_in.items():
        ghost(ghost_id, f"`names.{ghost_id}`")
        if not isinstance(name, str) or not GHOST_NAME_RE.match(name):
            raise ConfigError(f"ghosts.yml: `names.{ghost_id}` must be one short name, like Max")
        names[ghost_id] = name
    taken = {e.get("name"): g for g, e in known.items() if isinstance(e, dict) and g not in names}
    for ghost_id, name in names.items():
        if name in taken or list(names.values()).count(name) > 1:
            raise ConfigError(f"ghosts.yml: `names.{ghost_id}` is {name}, a name another ghost of the cast has")
    return GhostSettings(roster=roster, lead=lead, pins=pins, roles=roles, kind_roles=kind_roles, pool=pool, exclude=exclude, work_roles=work_roles,
                         names=names)


def repo_root() -> str:
    """The checkout this script lives in (scripts/agentlib/ -> repo root)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# What a person changes to pause a project, leave a repository out, lower a limit or move a repository's home.
SETTINGS = ("business.yml", "policy.yml", "projects.yml")


def settings_digest(root: str | None = None) -> str:
    """One SHA-256 over the three settings files, each by its name and with a missing one said as missing. A plan carries
    the one it was made with (`settings`), so that nothing of it is used under other settings (scripts/next_starts.py)."""
    found = []
    for name in SETTINGS:
        try:
            with open(os.path.join(root or repo_root(), name), "rb") as handle:
                found.append([name, hashlib.sha256(handle.read()).hexdigest()])
        except FileNotFoundError:
            found.append([name, None])
    return hashlib.sha256(json.dumps(found).encode("ascii")).hexdigest()


# The parts of the three settings files that cannot change whether or how a start the last plan worked out is allowed
# (scripts/next_starts.py, `start_settings`): each is read from main by the run itself, at its own prepare or later, and
# no part of a kept start (its brief, writer, scope or grant) comes from it. Every other part counts, a key nobody thought
# of too, and a new key counts until it is put here. A `*` stands for one project's name. Checked against the code by
# tests/test_next_starts_settings.py (no reader in the planner, Act or the start's path). Money, pauses, limits, people,
# scope (but its `open_web`), homes, writers and the start rules always count.
START_FREE = {
    # Where each ledger is written (store, GitHub or both): read by the ledger steps (ledger_sources.py, ledger_pass.py), never a start.
    ("business.yml", "ledger_sources"): "where the ledgers are written; read by the ledger steps, not by a start",
    # The lab gate's thinking budget: read by review.py when it reviews, from main.
    ("business.yml", "review", "lab_thinking_budget"): "the lab gate's thinking budget; read by the review when it reviews",
    # The vision judge's fallbacks: read by the vision judge when it judges (visionjudge.py, usersession.py), from main.
    ("business.yml", "review", "vision_fallback_models"): "the vision judge's fallback models; read when a render is judged",
    # The public guard's code comparison and the engine's private copies: work.py reads them in the run's own checks.
    ("business.yml", "public_guard", "compare_code"): "whether a public change is compared with private code; work.py's own check",
    ("business.yml", "public_guard", "engine_copies"): "the engine's private copies to compare with; work.py's own check",
    # Whether a writer's run may read the open web: work.py reads it at the run's prepare (the Lead's and the tick form's too, no start).
    ("business.yml", "scope", "open_web"): "whether the writer may read the open web; work.py reads it at the run's prepare",
    # A project's tests and their time: work.py runs them (projects.Registry.test, targeted_test), from main's projects.yml.
    ("projects.yml", "projects", "*", "test"): "the project's test command; work.py runs it from main's projects.yml",
    ("projects.yml", "projects", "*", "targeted_test"): "the project's quick test command; work.py runs it from main's projects.yml",
    ("projects.yml", "projects", "*", "test_minutes"): "how long the project's tests may take; read with its test command by the run",
    # A project's one-line description: the status feed and a run's own reading show it.
    ("projects.yml", "projects", "*", "about"): "the project's one-line description; shown by the feed, read by a run from main",
}


def _without(data, path: tuple):
    """`data` with the part at `path` taken out (a `*` matches each key at its place), the rest as it was."""
    if not path or not isinstance(data, dict):
        return data
    head, rest = path[0], path[1:]
    out = dict(data)
    for key in [k for k in out if head == "*" or k == head]:
        if rest:
            out[key] = _without(out[key], rest)
        else:
            del out[key]
    return out


class SettingsUnread(ValueError):
    """A settings file that does not parse: nothing of a kept plan is used under it."""


def start_settings(root: str | None = None) -> dict:
    """{part: its SHA-256} of the three settings files as they parse, less START_FREE: each top-level key of
    business.yml and policy.yml, each project of projects.yml, a missing file as one part said as missing. A comment or
    the layout changes nothing; any other key does, a new one too. Raises SettingsUnread for a file that does not parse."""
    parts: dict = {}
    for name in SETTINGS:
        try:
            with open(os.path.join(root or repo_root(), name), encoding="utf-8") as handle:
                text = handle.read()
        except FileNotFoundError:
            parts[name] = None
            continue
        try:
            data = miniyaml.loads(text)
        except Exception as error:  # noqa: BLE001 - whatever does not parse, nothing kept is used under it
            raise SettingsUnread(f"{name} does not parse ({type(error).__name__})") from None
        if not isinstance(data, dict):
            raise SettingsUnread(f"{name} is not a mapping")
        for path in [p[1:] for p in START_FREE if p[0] == name]:
            data = _without(data, path)
        rows = [(f"{name}:projects.{project}", value) for project, value in (data.get("projects") or {}).items()] \
            if name == "projects.yml" and isinstance(data.get("projects"), dict) else []
        rows += [(f"{name}:{key}", value) for key, value in data.items() if not rows or key != "projects"]
        for part, value in rows:
            parts[part] = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
    return parts


def roster_ids(root: str) -> set | None:
    """The ids of the cast beside business.yml (ghosts/cast.json), or None
    when it is not there or not readable (agentlib/ghosts.py reads it
    strictly and says why)."""
    try:
        with open(os.path.join(root, "ghosts", "cast.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(256 * 1024 + 1))
        return {entry["id"] for entry in data["ghosts"] if isinstance(entry.get("id"), str)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _runs_on_the_forge(control_repo: str, homes: str | None = None) -> bool:
    """Whether the control repository lives on the lab's forge (projects.yml `home`), where every line of Reviews is the
    store's. Its home, not where this job runs (that is keptverdict.none_here, about GitHub's artifacts): business.yml says
    the same thing to a job at GitHub and to one on the forge. A run on the forge is always one of a control repository
    that lives there, and a model's pod has no list to ask. A list that doesn't load is for its own readers to refuse.
    `homes`: the projects.yml of a business.yml read by its path (`load`). Without one there, as in a call's folder at the
    desk, which gets business.yml alone, the company's own tick is the one to refuse the setting."""
    from . import projects
    if os.environ.get("AGENT_RUN_PLACE", "").strip() == "forge":
        return True
    if homes is not None and not os.path.lexists(homes):
        return True
    try:
        return projects.home(projects.load_homes(homes) if homes else projects.load_homes(), control_repo) != projects.DEFAULT_HOME
    except (projects.ProjectsError, OSError, UnicodeDecodeError, ValueError):
        return True


def _schedule_ids(found, where: str) -> tuple[str, ...]:
    if not isinstance(found, list) or not all(isinstance(job, str) and _SCHEDULE_PIN_RE.fullmatch(job) for job in found) or len(set(found)) != len(found):
        raise ConfigError(f"{where} must be a list of schedules' ids, each once")
    return tuple(found)


FORGE_TRIALS = "forge-trials.yml"


def _forge_trials(folder: str, cfg: Config) -> tuple[str, ...]:
    """The jobs forge-trials.yml names, none without the file. It is no key of business.yml, because every service in the lab
    refuses that file whole over a key it doesn't know: a name would wait until all of them had a newer image."""
    try:
        with open(os.path.join(folder, FORGE_TRIALS), encoding="utf-8") as handle:
            data = miniyaml.loads(handle.read())
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError, miniyaml.YamlError) as error:
        raise ConfigError(f"{FORGE_TRIALS} could not be read: {error}") from None
    if not isinstance(data, dict) or set(data) != {"trials"}:
        raise ConfigError(f"{FORGE_TRIALS} has one key, `trials`")
    trials = _schedule_ids(data["trials"], f"`trials` in {FORGE_TRIALS}")
    if trials and not any("schedule" in kinds for name, kinds in cfg.forge_runs.items() if name.lower() == cfg.control_repo.lower()):
        raise ConfigError(f"{FORGE_TRIALS} needs `schedule` among the control repository's kinds in business.yml `forge_runs`")
    return trials


def _named_ahead(cfg: Config, homes: str | None) -> Config:
    """`cfg` without the names in `forge_runs` that projects.yml still has at GitHub. business.yml is a person's to change, so it
    may name a repository before its move: until its `home` says `forge`, it is as if it weren't named, and GitHub starts its
    runs. A name projects.yml doesn't list stays, and so does every one while that file is missing or doesn't load: then
    nobody knows a home, and a name left out would start its runs at GitHub."""
    from . import projects
    if not cfg.forge_runs or homes is not None and not os.path.lexists(homes):
        return cfg
    try:
        registry = projects.load_homes(homes)
    except (projects.ProjectsError, OSError, UnicodeDecodeError, ValueError) as error:
        # Not on stdout: what some commands print there is read by a program.
        print(f"::warning::projects.yml could not be read, so every repository that business.yml's `forge_runs` names counts as "
              f"living on the forge: {type(error).__name__}: {' '.join(str(error).split())[:300]}", file=sys.stderr)
        return cfg
    ahead = {name for name in cfg.forge_runs if registry.get(name) is not None and projects.home(registry, name) == projects.DEFAULT_HOME}
    return replace(cfg, forge_runs={name: kinds for name, kinds in cfg.forge_runs.items() if name not in ahead}) if ahead else cfg


def load(path: str | None = None, need_timezone: bool = True) -> Config:
    homes = os.path.join(os.path.dirname(os.path.abspath(path)), "projects.yml") if path else None
    path = path or os.path.join(repo_root(), "business.yml")
    with open(path, encoding="utf-8") as handle:
        cfg = parse(handle.read(), need_timezone=need_timezone, roster=roster_ids(os.path.dirname(os.path.abspath(path))), homes=homes)
    if cfg.existing_tests_judged:
        from . import ownertests
        cfg = replace(cfg, owner_tests=ownertests.read(os.path.dirname(os.path.abspath(path))))
    trials = _forge_trials(os.path.dirname(os.path.abspath(path)), cfg)
    cfg = _named_ahead(cfg, homes)
    return replace(cfg, forge_trials=trials) if trials else cfg
