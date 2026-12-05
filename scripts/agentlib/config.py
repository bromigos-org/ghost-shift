"""Loads and validates `business.yml`: the one file that makes this repo a
particular business's agents. Everything else is generic."""

from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import envfit, globs, miniyaml, writerfallback

__all__ = ["Config", "ConfigError", "ShellSet", "SHELL_ARCHES", "CONTROL_CLOSED", "CONTROL_GATED", "control_closed", "control_gated", "PlaneTickets", "PlaneProject", "TrackerTickets", "TrackerProject", "TRACKERS", "load", "parse", "repo_root", "NAME_RE", "ACCOUNT_SOURCES", "PLANE_EVENTS",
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

LABEL_KEYS = ("ready", "filed", "pr", "working", "stuck", "blocked", "digest", "state")
# Labels a business.yml may leave out, with what they are then called.
# `lead`: on every ticket the lead asked for (docs/lead.md).
# `plane`: on every issue the system files for a Plane work item (docs/plane.md).
# `linear`: on every issue the system files for a Linear issue (docs/linear.md).
OPTIONAL_LABELS = {"lead": "agent-lead", "plane": "agent-plane", "linear": "agent-linear",
                   # A ticket only a builder can do (it needs a file no ghost may change): off the ghosts' queue.
                   "builder": "agent-builder"}
LIMIT_DEFAULTS = {
    "max_parallel_work": 2,
    "max_new_work_per_tick": 4,
    "max_turns": 150,
    "timeout_minutes": 90,
    "max_fix_attempts": 2,
    "max_review_rounds": 2,
    "max_reviews_per_ticket": 6,
    # The gate's reviews that asked for changes, over all of a ticket's attempts, before it goes to the
    # lead's moves (or a person) instead of more rounds (the related change, docs/how-it-works.md "Review rounds").
    "max_findings_rounds": 2,
    "review_fix_rounds": 2,
    "max_changed_lines": 1000,
    "max_uncounted_lines": 20000,
    "max_unverified_lines": 3000,
    "no_checks_grace_minutes": 10,
    "account_cooldown_hours": 5,
    "review_tries": 3,
    "review_retry_minutes": 30,
    "max_diff_bytes": 400000,
    "schedule_max_turns": 60,
    "schedule_timeout_minutes": 30,
    "schedule_tries_per_day": 2,
    "schedule_window_hours": 3,
    "clone_depth": 200,
    "max_artifact_megabytes": 1500,
    "max_push_megabytes": 50,
    "max_push_files": 2000,
    "tick_minutes": 10,
    "plan_reserve": 1000,
}
LIMIT_RANGES = {
    "max_parallel_work": (1, 20),
    "max_new_work_per_tick": (0, 50),
    "max_turns": (1, 1000),
    "timeout_minutes": (5, 350),
    "max_fix_attempts": (0, 20),
    "max_review_rounds": (1, 20),
    # The gate's reviews of one ticket over all its attempts, kept work and
    # re-labelling included; only a person's reset line starts it again
    # (docs/how-it-works.md, "Kept work and the review cap").
    "max_reviews_per_ticket": (1, 50),
    "max_findings_rounds": (1, 20),
    # Inside one work run: after the gate asks for changes, the author fixes
    # its own commits and the gate reviews again, at most this many times
    # (docs/how-it-works.md, "Fix rounds"). 0 turns them off.
    "review_fix_rounds": (0, 5),
    "max_changed_lines": (10, 1000000),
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
    # The App installation's allowance kept for runs' publishes: a tick a
    # run woke plans only while what is left above it covers the scheduled
    # Plans before the reset, and a scheduled tick only while it is not
    # under it (agentlib/pace.py; docs/how-it-works.md, "The pace").
    "plan_reserve": (0, 20000),
}
SECOND_REVIEWERS = ("", "claude", "gateway")
MAX_GATE_FALLBACKS = 3
# Globs as in agentlib/globs.py: `**` is any number of segments, `*` stays
# inside one, and a pattern with no slash is tried against every segment.
DEFAULT_HIGH_RISK = (
    "*auth*", "*session*", "*login*", "*oauth*", "*payment*", "*billing*", "*stripe*", "*migrations*", "*terraform*", "*Dockerfile*",
    "**/helm/**", "**/gitops/**", "**/ansible/**", ".github/**",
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
from .controlpaths import CONTROL_CLOSED, CONTROL_GATED, control_closed, control_gated  # noqa: E402,F401

@dataclass(frozen=True)
class PlaneProject:
    """One Plane project (or Linear team) whose ready items ghosts take: its
    identifier (`ACME`; a Linear team's key), the repository an item goes
    to when it names none with a `repo:<name>` label ("" for none), and the
    state for each event."""
    identifier: str
    default_repo: str = ""
    states: dict = field(default_factory=lambda: dict(PLANE_EVENTS))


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
            raise ConfigError(f"`{where_}.ghosts.{ghost_id}` is not a ghost of the public identity index (ghosts/public-index.json)")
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


def _tracker(data, kind: str = "plane", roster=None) -> PlaneTickets | None:
    """`tickets.<kind>`, or None when it is absent: then nothing about that
    tracker happens anywhere."""
    if data is None:
        return None
    where_ = f"tickets.{kind}"
    holds, what, whose = TRACKERS[kind]["holds"], TRACKERS[kind]["what"], TRACKERS[kind]["whose"]
    if not isinstance(data, dict):
        raise ConfigError(f"`{where_}` must be a mapping")
    _unknown(data, ("workspace", "url", "ready_label", holds, "file_project", *PLANE_LIMITS,
                    *(("documents",) if kind == "linear" else ("ghosts", "proposals", "early_tick", "moved_from_intake"))), where_)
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
        _unknown(entry, ("default_repo", "states"), where)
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
        projects.append(PlaneProject(identifier=identifier, default_repo=default_repo, states=states))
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
    return PlaneTickets(workspace=workspace, url=url, ready_label=label, projects=tuple(projects), kind=kind, documents=documents, file_project=file_project,
                        ghosts=ghosts, proposals=proposals, early_tick=early_tick, moved_from_intake=moved, **limits)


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


@dataclass(frozen=True)
class ShellSet:
    """One of the shell pool's sets (business.yml `runners.shells`): its own
    runner label, the architecture of its machine and how many runners it
    holds at once (the lab's maxRunners for it). docs/how-it-works.md,
    "Which shell set"."""
    label: str
    arch: str
    runners: int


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
    # The shell pool's sets, each by its own label (business.yml
    # `runners.shells`), in the order listed: the planner sends a model job
    # to the one with the most free room. Empty: one label for the pool, as
    # the repository variables say (AGENT_SHELL and its -any and size labels).
    shell_sets: tuple = ()
    # The control repository (docs/security.md, "What ghosts never change"):
    # `closed` (the default) keeps every ghost out of it; `gated` lets ghosts
    # build there and open pull requests, never in CONTROL_CLOSED; the engine
    # merges a ghost's approved change there only when it touches no closed
    # or gated path, and a person merges the rest (controlpaths.merge_refused).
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
    review_gateway_url: str = ""
    review_prefilter_model: str = ""
    review_gate_model: str = ""
    review_gate_fallback_models: tuple[str, ...] = ()
    review_model_families: dict = field(default_factory=dict)
    # The design judge (agentlib/visionjudge.py): a multimodal model that
    # scores a visual ticket's renders. Default: the gate model. `api` is the
    # gateway route it is asked on (`responses` for the frontier models,
    # `chat` for an OpenAI-compatible chat model such as a lab vision model);
    # `family` names its model family when its name does not say it.
    review_vision_model: str = ""
    review_vision_api: str = "responses"
    review_vision_family: str = ""
    # Further design judges, in order (the related change): each asked only when the one
    # before cannot serve, and only one of another family than the author's.
    review_vision_fallback_models: tuple[str, ...] = ()
    review_second: str = ""
    review_second_models: tuple[str, ...] = ()
    high_risk_paths: tuple[str, ...] = ()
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
    writers_second_try: str = "other_family"
    writers_schedules_on_claude: bool = True
    # `writers.lanes` (docs/how-it-works.md, "Which model writes", the related change):
    # each kind of work and the writers that suit it, in order. A tuple of
    # Lane, in the file's order; a ticket takes the first lane it matches.
    writers_lanes: tuple = ()
    # `environment` (agentlib/envfit.py; the related change): what the lab's shell
    # lacks today (a ticket that needs one of these never starts there), and
    # when the lab last changed the shell (an agent's stop on its machine
    # before that no longer holds a ticket off it).
    #   lacks          github_downloads, network, gpu, device, tool, memory
    #                  (default: github_downloads, gpu, device)
    #   fixed_since    a time; empty: never
    environment_lacks: tuple = envfit.DEFAULT_LACKS
    environment_fixed_since: object = None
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
    # The lab's trace store's collector (the related change, agentlib/traces.py): OTLP
    # over HTTP, in-cluster. '' (no `traces` block): runs send no spans.
    traces_endpoint: str = ""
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
    copilot_engine_monthly_credits: int = 0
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
    ticket_style_enforce: bool = False      # refuse a ghost's or a schedule's ticket below docs/ticket-style.md after the rewrite pass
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
    timezone: str = "UTC"
    accounts_source: str = "broker"
    # `events.early_tick` (docs/events.md): the heartbeat waits on the
    # broker's bell for events on the bus, as it does for Plane's with
    # `tickets.plane.early_tick`. Off unless on.
    events_early_tick: bool = False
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

    def coordinator(self) -> str:
        """The GitHub login of the person `people` names as the coordinator, or ''."""
        return next((login for login, names in self.people.items() if names.get("role") == "coordinator"), "")

    def tracker_name(self, login: str, kind: str) -> str:
        """The display name `people` gives this person in that tracker, or ''."""
        return (self.people.get(login) or {}).get(kind, "")

    @property
    def trackers(self) -> tuple:
        """The configured ticket sources' kinds (docs/tickets.md), in a
        fixed order: `plane`, then `linear`."""
        return tuple(kind for kind in TRACKERS if getattr(self, kind) is not None)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def label(self, key: str) -> str:
        return self.labels[key]

    def limit(self, key: str) -> int:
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
        there, never in CONTROL_CLOSED, and a person merges what they write
        that touches a closed or gated path (docs/security.md, "What ghosts
        never change").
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

    def high_risk(self, path: str) -> bool:
        """Does this path call for a second reviewer?"""
        return any(globs.match_any_segment(pattern, path, ignore_case=True) for pattern in self.high_risk_paths)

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
    (amd64 or arm64) and `runners` (how many at once, 0 to 64; 0 lists a set
    the planner never picks). Never a lane's label: a model job sent there
    would run beside the credentials the shell keeps it from."""
    if not isinstance(data, dict):
        raise ConfigError("`runners.shells` must be a mapping of runner labels")
    out = []
    for label, spec in data.items():
        _match(label, _RUNNER_RE, "a `runners.shells` label")
        if label in (lane, f"{lane}-amd64"):
            raise ConfigError(f"`runners.shells.{label}` is the lane's own label; a shell set has its own")
        if not isinstance(spec, dict):
            raise ConfigError(f"`runners.shells.{label}` must be a mapping with `arch` and `runners`")
        _unknown(spec, ("arch", "runners"), f"runners.shells.{label}")
        arch = _need(spec, "arch", str, f"runners.shells.{label}.")
        if arch not in SHELL_ARCHES:
            raise ConfigError(f"`runners.shells.{label}.arch` is one of {', '.join(SHELL_ARCHES)}")
        count = _need(spec, "runners", int, f"runners.shells.{label}.")
        if not 0 <= count <= MAX_SHELL_RUNNERS:
            raise ConfigError(f"`runners.shells.{label}.runners` is 0 to {MAX_SHELL_RUNNERS}")
        out.append(ShellSet(label=label, arch=arch, runners=count))
    return tuple(out)


def _unknown(data: dict, known, where: str):
    extra = sorted(set(data) - set(known))
    if extra:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(extra)}")


def parse(text: str, need_timezone: bool = True, roster=None) -> Config:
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
            "agent_model", "work_gpt", "work_local", "schedule_model", "schedule_local", "merge_method", "timezone", "accounts", "tickets", "people", "commits", "hub", "ticket_style",
            "public_guard", "sessions", "copilot", "writers", "events", "environment", "traces",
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
    _unknown(runners, ("lane", "public", "shells"), "runners")
    lane = _match(_need(runners, "lane", str, "runners."), _RUNNER_RE, "`runners.lane`")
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
    _unknown(scope, ("include_public", "control_repo", "trial_repos", "trial_wait_minutes"), "scope")
    include_public = scope.get("include_public", False)
    if not isinstance(include_public, bool):
        raise ConfigError("`scope.include_public` must be true or false")
    control_repo_mode = scope.get("control_repo", "closed")
    if control_repo_mode not in ("closed", "gated"):
        raise ConfigError("`scope.control_repo` must be closed or gated")
    # Trial repositories (docs/how-it-works.md, "Trial repositories"): exact
    # names, never the control repository, never also excluded.
    trial_repos = scope.get("trial_repos", [])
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
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"`limits.{key}` must be a number")
        low, high = LIMIT_RANGES[key]
        if not low <= value <= high:
            raise ConfigError(f"`limits.{key}` must be between {low} and {high}")
        limits[key] = value

    review = _need(data, "review", dict)
    _unknown(review, ("gateway_url", "prefilter_model", "gate_model", "gate_fallback_models", "second_reviewer", "second_models", "high_risk_paths", "vision_model", "vision_api",
                      "vision_family", "vision_fallback_models", "model_families"), "review")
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
            or len(second_models) > MAX_GATE_FALLBACKS + 1 or len(set(second_models)) != len(second_models)):
        raise ConfigError("`review.second_models` must name up to four distinct gateway models, each a plain name of at most 64 characters")
    if (second == "gateway") != bool(second_models):
        raise ConfigError("`review.second_models` is required only for `review.second_reviewer: gateway`")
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
    _unknown(work_local, ("model", "merge", "context_tokens", "layer"), "work_local")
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
    work_gpt = data.get("work_gpt", {}) or {}
    if not isinstance(work_gpt, dict):
        raise ConfigError("`work_gpt` must be a mapping")
    _unknown(work_gpt, ("model", "fallback_models", "merge", "claude_for", "harness"), "work_gpt")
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
    _unknown(plan, ("on", "plan_credits", "engine_monthly_credits"), "copilot")
    copilot_on = plan.get("on", False)
    if not isinstance(copilot_on, bool):
        raise ConfigError("`copilot.on` must be true or false")
    copilot_plan = plan.get("plan_credits", 20000)
    copilot_engine = plan.get("engine_monthly_credits", 0)
    for name, value in (("plan_credits", copilot_plan), ("engine_monthly_credits", copilot_engine)):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
            raise ConfigError(f"`copilot.{name}` must be a whole number of credits")
    for name, value in (("review.gate_model", gate_model), ("review.prefilter_model", prefilter_model), ("review.vision_model", vision_model),
                        ("agent_model", agent_model), ("work_gpt.model", work_gpt_model), ("work_local.model", work_local_model),
                        ("schedule_local.model", local_model), ("schedule_local.structure_model", structure_model),
                        ("schedule_local.gateway_model", gateway_model)):
        if value.startswith("copilot-"):
            raise ConfigError(f"`{name}` names a Copilot model: the Copilot plan is only ever a fallback (docs/copilot.md)")
    if not copilot_on:
        fallbacks = [m for m in fallbacks if not m.startswith("copilot-")]
        gateway_fallbacks = [m for m in gateway_fallbacks if not m.startswith("copilot-")]
        vision_fallbacks = [m for m in vision_fallbacks if not m.startswith("copilot-")]
        second_models = [m for m in second_models if not m.startswith("copilot-")]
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
    # Each subscription with its price and who pays it (the related change follow-up):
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
    traces_endpoint = traced.get("endpoint", "")
    if traces_endpoint and (not isinstance(traces_endpoint, str)
                            or not re.fullmatch(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?/?", traces_endpoint)):
        raise ConfigError("`traces.endpoint` must be the collector's address, http://host:port (OTLP over HTTP)")
    writers = data.get("writers", {}) or {}
    if not isinstance(writers, dict):
        raise ConfigError("`writers` must be a mapping")
    _unknown(writers, ("weights", "account_five_hour_pct", "account_week_pct", "second_try", "schedules_on_claude", "lanes"), "writers")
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
    second_try = writers.get("second_try", "other_family")
    if second_try not in ("other_family", "important"):
        raise ConfigError("`writers.second_try` is other_family or important")
    lanes = parse_lanes(writers.get("lanes"), work_gpt_model, work_local_model)
    schedules_on_claude = writers.get("schedules_on_claude", True)
    if not isinstance(schedules_on_claude, bool):
        raise ConfigError("`writers.schedules_on_claude` must be true or false")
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

    style = data.get("ticket_style", {})
    if not isinstance(style, dict):
        raise ConfigError("`ticket_style` must be a mapping")
    _unknown(style, ("enforce",), "ticket_style")
    ticket_style_enforce = style.get("enforce", False)
    if not isinstance(ticket_style_enforce, bool):
        raise ConfigError("`ticket_style.enforce` must be true or false")

    guard = data.get("public_guard", {})
    if not isinstance(guard, dict):
        raise ConfigError("`public_guard` must be a mapping")
    _unknown(guard, ("terms", "patterns", "sites"), "public_guard")
    public_terms, public_patterns = guard.get("terms", []), guard.get("patterns", [])
    public_sites = guard.get("sites", [])
    if not isinstance(public_sites, list) or len(public_sites) > 20 or not all(isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", t) for t in public_sites):
        raise ConfigError("`public_guard.sites` must be a list of up to 20 repository names")
    if not isinstance(public_terms, list) or len(public_terms) > 200 or not all(isinstance(t, str) and 2 <= len(t.strip()) <= 80 for t in public_terms):
        raise ConfigError("`public_guard.terms` must be a list of up to 200 words or phrases of 2 to 80 characters")
    if not isinstance(public_patterns, list) or len(public_patterns) > 50 or not all(isinstance(t, str) and 1 <= len(t) <= 300 for t in public_patterns):
        raise ConfigError("`public_guard.patterns` must be a list of up to 50 regular expressions")
    for number, pattern in enumerate(public_patterns):
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(f"`public_guard.patterns[{number}]` is not a regular expression: {error}") from None

    live = data.get("sessions", {})
    if not isinstance(live, dict):
        raise ConfigError("`sessions` must be a mapping")
    _unknown(live, ("transcript", "secret_patterns", "steer", "orders", "wheel", "schedule_edits"), "sessions")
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

    accounts = data.get("accounts", {})
    if not isinstance(accounts, dict):
        raise ConfigError("`accounts` must be a mapping")
    _unknown(accounts, ("source",), "accounts")
    accounts_source = accounts.get("source", "broker")
    if accounts_source not in ACCOUNT_SOURCES:
        raise ConfigError(f"`accounts.source` must be one of {', '.join(ACCOUNT_SOURCES)}")

    # The event bus (docs/events.md): its sources are the lab's registry;
    # here only whether the heartbeat waits on the bell for them.
    events = data.get("events", {})
    if not isinstance(events, dict):
        raise ConfigError("`events` must be a mapping")
    _unknown(events, ("early_tick",), "events")
    events_early_tick = events.get("early_tick", False)
    if not isinstance(events_early_tick, bool):
        raise ConfigError("`events.early_tick` must be true or false")

    # Where else work comes from (docs/tickets.md). Absent: nowhere else.
    tickets = data.get("tickets", {})
    if not isinstance(tickets, dict):
        raise ConfigError("`tickets` must be a mapping")
    _unknown(tickets, tuple(TRACKERS), "tickets")
    trackers = {kind: _tracker(tickets.get(kind), kind, roster) for kind in TRACKERS}
    if accounts_source != "broker":
        # A tracker's token is with the account broker and nowhere at
        # GitHub: without the broker there is no way to it, and the block is
        # read by nothing (as policy.yml is then).
        trackers = {kind: None for kind in TRACKERS}

    people = _people(data.get("people", {}))
    # The business's internal ghost workspace (docs/hub.md); with the broker only.
    hub = _hub(data.get("hub"), trackers) if accounts_source == "broker" else None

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
        control_repo_mode=control_repo_mode,
        trial_repos=tuple(trial_repos),
        trial_wait_minutes=trial_wait,
        review_gateway_url=gateway.rstrip("/"),
        review_prefilter_model=prefilter_model,
        review_gate_model=gate_model,
        review_gate_fallback_models=tuple(fallbacks),
        review_model_families=dict(model_families),
        review_vision_model=vision_model,
        review_vision_api=vision_api,
        review_vision_family=vision_family,
        review_vision_fallback_models=tuple(vision_fallbacks),
        review_second=second,
        review_second_models=tuple(second_models),
        high_risk_paths=tuple(high_risk),
        agent_model=agent_model,
        work_gpt_model=work_gpt_model,
        work_gpt_fallback_models=tuple(writer_fallbacks),
        work_gpt_merge=work_gpt_merge,
        work_gpt_harness=work_gpt_harness,
        work_local_model=work_local_model,
        work_local_merge=work_local_merge,
        work_local_context_tokens=work_local_context,
        work_local_layer=work_local_layer,
        writers_weights=weights,
        writers_account_five_hour_pct=shares["account_five_hour_pct"],
        writers_account_week_pct=shares["account_week_pct"],
        writers_second_try=second_try,
        writers_schedules_on_claude=schedules_on_claude,
        writers_lanes=lanes,
        environment_lacks=tuple(lacks),
        environment_fixed_since=fixed_at,
        work_gpt_claude_labels=work_gpt_claude_for["labels"],
        work_gpt_claude_words=work_gpt_claude_for["words"],
        schedule_model=schedule_model,
        schedule_local_model=local_model,
        schedule_search_url=search_url,
        schedule_structure_model=structure_model,
        schedule_gateway_model=gateway_model,
        schedule_gateway_fallback_models=tuple(gateway_fallbacks),
        copilot_on=copilot_on,
        traces_endpoint=(traces_endpoint or "").rstrip("/"),
        traces_plans=traces_plans,
        traces_subscriptions=tuple(traces_subscriptions),
        traces_lab_usd_per_million=traces_lab,
        copilot_plan_credits=copilot_plan,
        copilot_engine_monthly_credits=copilot_engine,
        schedule_context_tokens=fits["context_tokens"],
        schedule_gateway_context_tokens=fits["gateway_context_tokens"],
        schedule_chars_per_token_tenths=fits["chars_per_token_tenths"],
        schedule_pack_tokens=fits["pack_tokens"],
        merge_method=merge_method,
        commit_attribution=commit_attribution,
        ticket_style_enforce=ticket_style_enforce,
        public_terms=tuple(t.strip() for t in public_terms),
        public_patterns=tuple(public_patterns),
        public_sites=tuple(t.lower() for t in public_sites),
        sessions_transcript=sessions_transcript,
        sessions_secret_patterns=tuple(secret_patterns),
        sessions_steer=sessions_steer,
        sessions_orders=sessions_orders,
        sessions_wheel=sessions_wheel,
        sessions_schedule_edits=sessions_schedule_edits,
        timezone=timezone,
        accounts_source=accounts_source,
        events_early_tick=events_early_tick,
        plane=trackers["plane"],
        linear=trackers["linear"],
        people=people,
        hub=hub,
    )


# ------------------------------------------------------------------ ghosts.yml
#
# Which ghost (a character of the public roster) wears each session: the
# business's mapping beside business.yml (docs/ghosts.md). Optional: without
# the file the public defaults apply. Strict like business.yml, and every id
# it names must be in the identity index (ghosts/public-index.json), which
# holds the public roster only: an id that is not there is refused, so no
# mapping can put anyone else on a shift.

GHOST_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
GHOST_ROLE_RE = re.compile(r"^[a-z][a-z_]{0,39}$")
GHOST_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
GHOST_POOLS = ("rotate", "pinned-only")
GHOST_REVIEW_SEATS = ("gate", "second")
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
    kind_roles: dict = field(default_factory=dict)
    pool: str = "rotate"
    exclude: tuple = ()
    # The roles whose ghosts write code (docs/ghosts.md): an item assigned in
    # the tracker to a ghost of another role never starts a work run.
    work_roles: tuple = ("coder", "tester", "ci_doctor")


GHOST_WORK_ROLES = ("coder", "tester", "ci_doctor")


def parse_ghosts(text: str | None, known: dict) -> GhostSettings:
    """`ghosts.yml` against the identity index (`known`: {id: entry}, each
    entry with its `role`). None or empty text: the public defaults."""
    data = {}
    if text is not None and text.strip():
        try:
            data = miniyaml.loads(text)
        except miniyaml.YamlError as error:
            raise ConfigError(f"ghosts.yml: {error}") from error
    _unknown(data, ("roster", "lead", "pins", "roles", "kind_roles", "pool", "exclude", "work_roles"), "ghosts.yml")

    def ghost(value, where: str) -> str:
        if not isinstance(value, str) or not GHOST_ID_RE.match(value):
            raise ConfigError(f"ghosts.yml: {where} is not a ghost id: {value!r}")
        if value not in known:
            raise ConfigError(f"ghosts.yml: {where} names `{value}`, which is not in the public identity index (ghosts/public-index.json)")
        return value

    roster = data.get("roster", "public")
    if roster != "public":
        # A tenant's own roster comes with its own index; only the public one
        # is known here.
        raise ConfigError("ghosts.yml: `roster` must be `public` (the only identity index this repository holds)")
    lead = ghost(data.get("lead", "vector"), "`lead`")
    if (known[lead] or {}).get("role") != "lead":
        raise ConfigError(f"ghosts.yml: `lead` is `{lead}`, whose role in the index is not `lead`")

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

    kind_roles: dict[str, str] = {}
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
    # A role the lead's task kinds map to writes code too.
    work_roles = tuple(dict.fromkeys([*work_in, *kind_roles.values()]))
    return GhostSettings(roster=roster, lead=lead, pins=pins, roles=roles, kind_roles=kind_roles, pool=pool, exclude=exclude, work_roles=work_roles)


def repo_root() -> str:
    """The checkout this script lives in (scripts/agentlib/ -> repo root)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def roster_ids(root: str) -> set | None:
    """The ids of the public identity index beside business.yml
    (ghosts/public-index.json), or None when it is not there or not
    readable (agentlib/ghosts.py reads it strictly and says why)."""
    try:
        with open(os.path.join(root, "ghosts", "public-index.json"), encoding="utf-8") as handle:
            data = json.loads(handle.read(256 * 1024 + 1))
        return {entry["id"] for entry in data["ghosts"] if isinstance(entry.get("id"), str)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def load(path: str | None = None, need_timezone: bool = True) -> Config:
    path = path or os.path.join(repo_root(), "business.yml")
    with open(path, encoding="utf-8") as handle:
        return parse(handle.read(), need_timezone=need_timezone, roster=roster_ids(os.path.dirname(os.path.abspath(path))))
