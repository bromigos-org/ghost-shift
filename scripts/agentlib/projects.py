"""The project registry: `projects.yml`, every repository the business keeps,
what it is and what "healthy" means for it (docs/projects.md).

    projects:
      app:
        status: active                 # active | maintained | paused | retired | fork
        about: "The company's web app."   # one line, 8 to 160 characters
        visibility: private            # public | private: what the repository is on GitHub
        healthy: [ci-green, bugs-triaged, deps-current, docs-match, release-cadence]
        release_by: coordinator        # who may tag or deploy: coordinator | owner | workflow | anyone | none
        release_flow: "A `v*` tag on main runs release.yml."   # how a release happens, from its workflows
        release_every_days: 30         # with `release-cadence`: a release at least this often
        release_tool: app              # optional: the repository whose release-prepare workflow writes this one's release files
        release_files: [VERSION, CHANGELOG.md]   # with release_tool: the files that tool writes, never edited by hand
        watched_by: [project-keeper, ci-doctor]   # the scheduled jobs that look at it (schedules/<id>.md)
        public_rules: ["No lab host names."]      # a public repository's own rules, besides "no private data"
        keeper_day: mon                # optional: the project keeper's day for it (else the rota picks one)
        module: "Web app"              # optional: the tracker module its tickets go in
        inferred: [release_every_days] # the keys above that were inferred, not read from the repository
        note: "Why it is paused."      # optional, one line
        shipped_by: release            # optional: how the session store learns it shipped: release | deploy
        deploy_workflow: deploy.yml    # with `shipped_by: deploy`: the workflow whose successful run on the default branch deploys it
        shipped_where: "the web app"   # optional, with shipped_by: where it goes, in a few words
        arch: amd64                    # optional: amd64 (the default) | any: which machines its runs may use
        sandbox: standard              # optional: small | standard (the default) | large: the work sandbox's size
        words: [phone, watch face]     # optional: the words it is known by; the lead's grooming settles a tracker item's repository from them
        test: "npm ci && npm test"     # optional: the command that runs its tests, in the sandbox, before the gate
        test_minutes: 15               # optional, with `test`: its time limit (1 to 60, default 15)
        uncounted:                     # optional: files that do not count toward max_changed_lines (the related change)
          apigen:                      # a name of the entry's own
            paths: ["internal/apigen/*.gen.go", "api/templates/**"]
            kind: generated            # generated | lock | golden
            check: "make gen-check"    # optional (generated, lock): run before the gate; red refuses the change
        decisions: .agents/decisions   # optional: the folder of its own decision records (else docs/decisions, else .agents/decisions)
        cache:                         # optional: its dependency caches, built by cache.yml (docs/caches.md)
          go: "."                      # an ecosystem (go: go.mod, go.sum; pnpm: pnpm-lock.yaml, package.json) and the folder of its lock file
        lab_charts:                    # optional: the lab charts that run an image built from it, and the paths that go into that image
          app-api: ["api/**", "go.sum"]   # a chart of the lab repository (helm/<chart>/values.yaml) -> 1 to 20 globs (docs/plane.md, "Shipping")
        merge_queue: true              # optional: the coordinator's merge queue serves it; approved, green pull requests are queued, not merged (agentlib/mergequeue.py)

`arch` says whether a ghost run for the repository may use the lane that
lands on either architecture (docs/how-it-works.md, "Lanes and
architectures"): `any` only once a real model job of it has started its CLI on
an arm64 machine of the lab (CI alone never starts the CLI). Left
out, or the file missing or unreadable, it is `amd64`: the run's lane jobs
ask for the amd64 lane (`AGENT_LANE_AMD64`) once the lab has one.

`sandbox` says which size of work sandbox its model's job asks for
(docs/how-it-works.md, "Sandbox sizes"): `small` for a repository whose
runs stay well under the small set's memory, `large` for one that outgrows
the standard set, `standard` (the default) for every other. A size the lab
has no set for falls back to `standard`.

`decisions` names the folder of the repository's own decision records
(docs/decisions/README.md), for a repository whose records are not in
`docs/decisions/`: one whose `docs/` folder is published, for one. Left
out, the gate reads `docs/decisions/` on its default branch, else
`.agents/decisions/`. A path from the repository's root, at most 120
characters, no `.` or `..` parts.

`test` is the repository's own test command. When it is there, a work run
runs it on the change in a job of its own before the gate (docs/how-it-works.md,
"Tests before the gate"), on the work sandbox of the repository's size,
with no credential at all: a red result goes back to the writer as a fix
round without asking the gate. One line, at most 500 characters.

Read by a strict parser over agentlib/miniyaml.py: an unknown key, a value of
the wrong kind or a rule that contradicts another (`release-cadence` without
`release_every_days`, `public_rules` on a private repository, health checks
on a retired one, `release_files` without `release_tool`) is an error with the
project's name.

A project with a `release_tool` never gets a hand-made release-prep ticket
(a version bump, a changelog section): `release_desk_item` turns one into a
single item for the coordinator's desk, "Run the release-prepare workflow",
which no ghost starts.

The rota (`rota`): every `active` or `maintained` project gets one day of the
week for the weekly project keeper (schedules/project-keeper.md): its
`keeper_day`, or else the least-loaded day, the projects taken in name order,
so the same file always gives the same days.

Business-neutral: the engine knows the keys and their rules; which
repositories exist and what they are is the business's file. Without a
projects.yml nothing reads one: `load` answers None.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from . import decisions as decisions_mod
from . import globs as globs_mod
from . import miniyaml
from .config import NAME_RE, repo_root

__all__ = ["Project", "Registry", "ProjectsError", "parse", "load", "rota", "day_of", "release_desk_item", "is_release_prep", "STATUSES", "HEALTH", "RELEASE_BY", "DAYS", "ROTA_STATUSES",
           "SHIPPED_BY", "ARCHS", "DEFAULT_ARCH", "trial_refusals"]

STATUSES = ("active", "maintained", "paused", "retired", "fork", "trial")
# Only these get a slot in the keeper's rota; paused, retired and forks are
# listed for people and never looked at by a job. A `trial` repository
# (business.yml `scope.trial_repos`, docs/how-it-works.md "Trial
# repositories") is private, releases nothing and is watched by no job: only
# a ticket a person labelled `model:<family>` runs there, and its merges
# mean nothing.
ROTA_STATUSES = ("active", "maintained")
# What "healthy" may mean for a project, each checked by code
# (agentlib/projecthealth.py) from what GitHub holds.
HEALTH = ("ci-green", "bugs-triaged", "deps-current", "docs-match", "release-cadence")
# Who may tag a release or deploy: the coordinator (the business's
# coordinating session) only, the owner only, the workflow by itself (a
# push to the default branch deploys), anyone with write access, or nobody
# (it does not release).
RELEASE_BY = ("coordinator", "owner", "workflow", "anyone", "none")
VISIBILITIES = ("public", "private")
# Which machines a repository's ghost runs may use: `amd64` (the default:
# its setup may download x86 binaries, an Android SDK, amd64-only images) or
# `any` (seen to work on arm64 too).
ARCHS = ("amd64", "any")
DEFAULT_ARCH = "amd64"
SANDBOXES = ("small", "standard", "large")
DEFAULT_SANDBOX = "standard"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEYS = ("status", "about", "visibility", "healthy", "release_by", "release_flow", "release_every_days", "release_tool", "release_files",
        "watched_by", "public_rules", "keeper_day", "module", "inferred", "note", "shipped_by", "deploy_workflow", "shipped_where", "arch", "model", "sandbox",
        "test", "test_minutes", "qa_profile", "qa_image", "uncounted", "decisions", "words", "cache", "lab_charts", "merge_queue")
# The dependency caches a repository asks for (docs/caches.md): each
# ecosystem once, with the folder of its lock file. Built from that folder's lock files only, on the
# default branch, by cache.yml; never by a model's job.
CACHE_ECOSYSTEMS = ("go", "pnpm")
MAX_CACHES = 4
# Files that do not count toward `max_changed_lines` (docs/how-it-works.md,
# "Uncounted files"), by kind: `generated` (with a `check` that regenerates
# and compares, or without one: then "not verified against its generator"),
# `lock` (a lock file; its `check` a frozen install) and `golden` (golden
# files, snapshots, captured fixtures). Still verified, still shown to the
# reviewer, and held to their own ceilings.
UNCOUNTED_KINDS = ("generated", "lock", "golden")
MAX_UNCOUNTED_ENTRIES = 12
MAX_UNCOUNTED_PATHS = 20
# A pattern may not cover hand-written code in general: `**/*.go` is refused,
# `internal/apigen/*.gen.go` and `**/*.golden` are not.
CODE_SUFFIXES = (".go", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".java", ".kt", ".kts", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp",
                 ".rb", ".php", ".cs", ".sh", ".bash", ".zsh", ".lua", ".dart", ".scala", ".sql", ".yml", ".yaml", ".json", ".toml", ".md", ".html", ".css", ".vue",
                 ".svelte")
MAX_TEST_CHARS = 500
DEFAULT_TEST_MINUTES = 15
# How the session store learns that a project's merged work reached people
# (agentlib/shipments.py): a published GitHub release (not a draft), or a
# successful run of a deploy workflow on the default branch. Only where one of
# these is the whole truth; a project without it is "not tracked", never guessed.
SHIPPED_BY = ("release", "deploy")
_WORKFLOW = re.compile(r"^[A-Za-z0-9._-]{1,80}\.ya?ml$")
MAX_RELEASE_FILES = 10
_RELEASE_PATH = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
_JOB = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_PROJECTS = 200
MAX_RULES = 10


class ProjectsError(ValueError):
    pass


@dataclass(frozen=True)
class Project:
    name: str
    status: str
    about: str
    visibility: str
    healthy: tuple[str, ...] = ()
    release_by: str = "none"
    release_flow: str = ""
    release_every_days: int = 0
    watched_by: tuple[str, ...] = ()
    public_rules: tuple[str, ...] = ()
    keeper_day: str = ""
    module: str = ""
    inferred: tuple[str, ...] = ()
    note: str = ""
    release_tool: str = ""
    release_files: tuple[str, ...] = ()
    shipped_by: str = ""
    deploy_workflow: str = ""
    shipped_where: str = ""
    arch: str = DEFAULT_ARCH
    # Which model family writes its ghosts' runs by preference (docs/how-it-works.md,
    # "Which model writes"): claude, gpt, or "" (whichever has room).
    model: str = ""
    sandbox: str = DEFAULT_SANDBOX
    # Its test command and time limit (docs/how-it-works.md, "Tests before the gate"); "" for none.
    test: str = ""
    test_minutes: int = DEFAULT_TEST_MINUTES
    # Files that do not count toward the size limit: ({paths, kind, check}, ...).
    uncounted: tuple = ()
    # The folder of its own decision records; "" for the default order.
    decisions: str = ""
    # Words that name this project in a tracker item that names no repository
    # (the lead's grooming settles the repository from them; agentlib/groom.py
    # `guess_repo`): its products and screens, lowercase.
    words: tuple = ()
    # Its dependency caches (docs/caches.md): (("go", "."), ...).
    cache: tuple = ()
    # The lab charts that run an image built from it, with the paths that go
    # into each image (docs/plane.md, "Shipping"): (("app-api", ("api/**",)), ...).
    lab_charts: tuple = ()
    # The coordinator's merge queue serves it (docs/how-it-works.md, "The merge
    # queue"): the engine queues its approved, green pull requests instead of
    # merging them itself (agentlib/mergequeue.py).
    merge_queue: bool = False
    qa_profile: str = ""
    qa_image: str = ""

    @property
    def kept(self) -> bool:
        """Does the keeper look at it (a slot in the rota)?"""
        return self.status in ROTA_STATUSES

    @property
    def public(self) -> bool:
        return self.visibility == "public"

    def label(self) -> str:
        """The tracker label that says which project an item is about: the
        same `repo:<name>` the tracker already routes ghost work by
        (docs/tickets.md); '' when it would pass GitHub's and Plane's 50."""
        label = f"repo:{self.name}"
        return label if len(label) <= 50 else ""


@dataclass(frozen=True)
class Registry:
    projects: tuple[Project, ...]

    def get(self, name: str) -> Project | None:
        lowered = name.lower()
        return next((p for p in self.projects if p.name.lower() == lowered), None)

    def names(self) -> list[str]:
        return [p.name for p in self.projects]

    def kept(self) -> list[Project]:
        return [p for p in self.projects if p.kept]

    def unknown_jobs(self, job_ids) -> list[str]:
        """`<project>: <job>` for each `watched_by` that names no job in
        schedules/: a registry that says a job watches a project the job
        does not exist for is wrong, and the tests say so."""
        known = set(job_ids)
        return [f"{p.name}: {job}" for p in self.projects for job in p.watched_by if job not in known]

    def arch(self, name: str) -> str:
        """`any` only for a listed repository that says so; `amd64` for
        every other name, listed or not."""
        project = self.get(name)
        return project.arch if project is not None else DEFAULT_ARCH

    def sandbox(self, name: str) -> str:
        """The repository's work sandbox size; `standard` for any other name."""
        project = self.get(name)
        return project.sandbox if project is not None else DEFAULT_SANDBOX

    def test(self, name: str) -> tuple[str, int]:
        """(the repository's test command, its minutes); ("", 0) for none."""
        project = self.get(name)
        return (project.test, project.test_minutes) if project is not None and project.test else ("", 0)

    def uncounted(self, name: str) -> tuple:
        """The repository's uncounted entries ({paths, kind, check}), or ()."""
        project = self.get(name)
        return project.uncounted if project is not None else ()

    def decision_folders(self, name: str) -> tuple[str, ...]:
        """Where the gate looks for the repository's own decision records,
        in order: the folder its entry names, alone; else `docs/decisions`,
        then `.agents/decisions` (the first that holds a record)."""
        project = self.get(name)
        return (project.decisions,) if project is not None and project.decisions else decisions_mod.FOLDERS

    def model(self, name: str) -> str:
        """The repository's preferred model family ("" when it has none)."""
        project = self.get(name)
        return project.model if project is not None else ""


def _text(value, low: int, high: int, what: str) -> str:
    if not isinstance(value, str) or not low <= len(value.strip()) <= high or _CONTROL.search(value):
        raise ProjectsError(f"{what} must be one line of {low} to {high} characters")
    return value.strip()


def uncounted_pattern(pattern) -> bool:
    """A glob an uncounted entry may name: a valid one that names something
    (a literal folder or file, `**/testdata/golden/**`) or a file kind that is
    not code (`**/*.golden`, `**/*.snap`); never `**`, `*` or `**/*.go`."""
    if not isinstance(pattern, str) or not globs_mod.valid(pattern) or len(pattern) > 200:
        return False
    last = pattern.split("/")[-1]
    suffix = re.fullmatch(r"\*((?:\.[A-Za-z0-9_-]{1,20}){1,3})", last)
    if suffix:
        # `*.gen.go`, `*.generated.ts`, `*.golden`, `*.snap`: a kind of file;
        # `*.go`, `*.py`: code in general, wherever it is.
        return suffix.group(1).lower() not in CODE_SUFFIXES
    return globs_mod.concrete(pattern) and "*" not in last.replace("**", "") if last != "**" else globs_mod.concrete(pattern)


def _uncounted(value, where: str) -> tuple:
    if not isinstance(value, dict) or len(value) > MAX_UNCOUNTED_ENTRIES:
        raise ProjectsError(f"{where} must be a mapping of at most {MAX_UNCOUNTED_ENTRIES} named entries")
    out = []
    for name, entry in value.items():
        at = f"{where}.{name}"
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", str(name)):
            raise ProjectsError(f"{at}: an entry's name is lower case letters, digits, - and _")
        if not isinstance(entry, dict) or not {"paths", "kind"} <= set(entry) or set(entry) - {"paths", "kind", "check"}:
            raise ProjectsError(f"{at} has `paths` and `kind`, and optionally `check`, and nothing else")
        paths = _list(entry["paths"], f"{at}.paths")
        if not 1 <= len(paths) <= MAX_UNCOUNTED_PATHS or not all(uncounted_pattern(p) for p in paths):
            raise ProjectsError(f"{at}.paths must be 1 to {MAX_UNCOUNTED_PATHS} globs that name something and are not code in general (`**/*.go` is not allowed)")
        kind = entry["kind"]
        if kind not in UNCOUNTED_KINDS:
            raise ProjectsError(f"{at}.kind must be one of: {', '.join(UNCOUNTED_KINDS)}")
        check = entry.get("check", "")
        if check and kind == "golden":
            raise ProjectsError(f"{at}: a golden entry has no `check` (it is shown to the reviewer, marked)")
        if not isinstance(check, str) or len(check) > MAX_TEST_CHARS or "\n" in check or "\x00" in check or check != check.strip():
            raise ProjectsError(f"{at}.check must be one line of at most {MAX_TEST_CHARS} characters")
        out.append({"name": str(name), "paths": tuple(paths), "kind": kind, "check": check})
    return tuple(out)


def _list(value, what: str) -> list:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ProjectsError(f"{what} must be a list")
    if len(set(map(str, value))) != len(value):
        raise ProjectsError(f"{what} lists something twice")
    return value


def _project(name: str, data) -> Project:
    where = f"projects.{name}"
    if not NAME_RE.match(name):
        raise ProjectsError(f"{where}: not a repository name")
    if not isinstance(data, dict):
        raise ProjectsError(f"{where} must be a mapping")
    extra = sorted(set(data) - set(KEYS))
    if extra:
        raise ProjectsError(f"{where}: unknown key(s): {', '.join(extra)}")
    for key in ("status", "about", "visibility"):
        if key not in data:
            raise ProjectsError(f"{where}: missing `{key}`")
    status = data["status"]
    if status not in STATUSES:
        raise ProjectsError(f"{where}.status must be one of: {', '.join(STATUSES)}")
    about = _text(data["about"], 8, 160, f"{where}.about")
    visibility = data["visibility"]
    if visibility not in VISIBILITIES:
        raise ProjectsError(f"{where}.visibility must be public or private")

    healthy = _list(data.get("healthy", []), f"{where}.healthy")
    if any(h not in HEALTH for h in healthy):
        raise ProjectsError(f"{where}.healthy: each one of {', '.join(HEALTH)}")
    kept = status in ROTA_STATUSES
    if healthy and not kept:
        raise ProjectsError(f"{where}: a {status} project has no health checks (leave out `healthy`)")
    if kept and not healthy:
        raise ProjectsError(f"{where}: an {status} project says what healthy means (`healthy`)")

    release_by = data.get("release_by", "none")
    if release_by not in RELEASE_BY:
        raise ProjectsError(f"{where}.release_by must be one of: {', '.join(RELEASE_BY)}")
    if status == "trial" and visibility != "private":
        raise ProjectsError(f"{where}: a trial repository is never public-facing (`visibility: private`)")
    if status == "trial" and release_by != "none":
        raise ProjectsError(f"{where}: a trial repository releases nothing (leave out `release_by`)")
    flow = data.get("release_flow", "")
    if release_by != "none":
        flow = _text(flow, 8, 400, f"{where}.release_flow")
    elif flow != "":
        flow = _text(flow, 8, 400, f"{where}.release_flow")
    every = data.get("release_every_days", 0)
    if isinstance(every, bool) or not isinstance(every, int) or not 0 <= every <= 365:
        raise ProjectsError(f"{where}.release_every_days must be a whole number from 1 to 365")
    if ("release-cadence" in healthy) != (every > 0):
        raise ProjectsError(f"{where}: `release-cadence` in `healthy` and `release_every_days` go together")
    if every and release_by == "none":
        raise ProjectsError(f"{where}: a project that does not release (`release_by: none`) has no release cadence")

    watched = _list(data.get("watched_by", []), f"{where}.watched_by")
    if any(not isinstance(j, str) or not _JOB.match(j) for j in watched):
        raise ProjectsError(f"{where}.watched_by must list job ids (schedules/<id>.md)")
    if watched and not kept:
        raise ProjectsError(f"{where}: no job watches a {status} project (leave out `watched_by`)")

    rules = _list(data.get("public_rules", []), f"{where}.public_rules")
    if len(rules) > MAX_RULES:
        raise ProjectsError(f"{where}.public_rules: at most {MAX_RULES}")
    rules = [_text(r, 8, 200, f"{where}.public_rules") for r in rules]
    if rules and visibility != "public":
        raise ProjectsError(f"{where}: `public_rules` are for a public repository")

    day = data.get("keeper_day", "")
    if day != "" and day not in DAYS:
        raise ProjectsError(f"{where}.keeper_day must be one of: {', '.join(DAYS)}")
    if day and not kept:
        raise ProjectsError(f"{where}: the keeper never looks at a {status} project (leave out `keeper_day`)")
    module = _text(data["module"], 1, 80, f"{where}.module") if "module" in data else ""
    note = _text(data["note"], 8, 300, f"{where}.note") if "note" in data else ""

    inferred = _list(data.get("inferred", []), f"{where}.inferred")
    wrong = [k for k in inferred if k not in data or k in ("inferred", "status")]
    if wrong:
        raise ProjectsError(f"{where}.inferred names what the entry does not say: {', '.join(map(str, wrong))}")

    tool = data.get("release_tool", "")
    files = _list(data.get("release_files", []), f"{where}.release_files")
    if tool != "" and (not isinstance(tool, str) or not NAME_RE.match(tool)):
        raise ProjectsError(f"{where}.release_tool must be a repository name")
    if bool(tool) != bool(files):
        raise ProjectsError(f"{where}: `release_tool` and `release_files` go together")
    if tool and release_by == "none":
        raise ProjectsError(f"{where}: a project that does not release (`release_by: none`) has no release tool")
    if len(files) > MAX_RELEASE_FILES or any(not isinstance(f, str) or not _RELEASE_PATH.match(f) or ".." in f.split("/") for f in files):
        raise ProjectsError(f"{where}.release_files: at most {MAX_RELEASE_FILES} exact repository paths")

    shipped_by = data.get("shipped_by", "")
    if shipped_by != "" and shipped_by not in SHIPPED_BY:
        raise ProjectsError(f"{where}.shipped_by must be one of: {', '.join(SHIPPED_BY)}")
    if shipped_by and release_by == "none":
        raise ProjectsError(f"{where}: a project that does not release (`release_by: none`) ships by nothing")
    workflow = data.get("deploy_workflow", "")
    if workflow != "" and (not isinstance(workflow, str) or not _WORKFLOW.match(workflow)):
        raise ProjectsError(f"{where}.deploy_workflow must be a workflow file's name, like deploy.yml")
    if (shipped_by == "deploy") != bool(workflow):
        raise ProjectsError(f"{where}: `shipped_by: deploy` and `deploy_workflow` go together")
    place = _text(data["shipped_where"], 4, 120, f"{where}.shipped_where") if "shipped_where" in data else ""
    if place and not shipped_by:
        raise ProjectsError(f"{where}: `shipped_where` goes with `shipped_by`")

    arch = data.get("arch", DEFAULT_ARCH)
    if arch not in ARCHS:
        raise ProjectsError(f"{where}.arch must be amd64 (the default) or any")
    model = data.get("model", "")
    if model not in ("", "claude", "gpt"):
        raise ProjectsError(f"{where}.model must be claude or gpt (or left out: whichever has room)")
    sandbox = data.get("sandbox", DEFAULT_SANDBOX)
    if sandbox not in SANDBOXES:
        raise ProjectsError(f"{where}.sandbox must be small, standard (the default) or large")
    test = data.get("test", "")
    if not isinstance(test, str) or len(test) > MAX_TEST_CHARS or "\n" in test or "\r" in test or "\x00" in test or (test != test.strip()):
        raise ProjectsError(f"{where}.test must be one line of at most {MAX_TEST_CHARS} characters")
    minutes = data.get("test_minutes", DEFAULT_TEST_MINUTES)
    if "test_minutes" in data and not test:
        raise ProjectsError(f"{where}: `test_minutes` goes with `test`")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 60:
        raise ProjectsError(f"{where}.test_minutes must be a whole number from 1 to 60")
    qa_profile, qa_image = data.get("qa_profile", ""), data.get("qa_image", "")
    if qa_profile not in ("", "board", "flutter"):
        raise ProjectsError(f"{where}.qa_profile must be board or flutter (or omitted)")
    if not isinstance(qa_image, str) or (qa_image and (not qa_profile or not re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}", qa_image))):
        raise ProjectsError(f"{where}.qa_image requires a profile and an immutable ghcr.io digest")
    uncounted = _uncounted(data.get("uncounted", {}), f"{where}.uncounted")
    folder = data.get("decisions", "")
    if folder != "" and (not isinstance(folder, str) or len(folder) > 120 or not _RELEASE_PATH.match(folder.rstrip("/"))
                         or any(part in (".", "..") for part in folder.rstrip("/").split("/"))):
        raise ProjectsError(f"{where}.decisions must be a folder's path from the repository's root, like .agents/decisions")
    caches = _caches(data.get("cache", []), f"{where}.cache")
    charts = _lab_charts(data.get("lab_charts", {}), f"{where}.lab_charts")

    queue = data.get("merge_queue", False)
    if not isinstance(queue, bool):
        raise ProjectsError(f"{where}.merge_queue must be true or false")
    words = data.get("words", [])
    if not isinstance(words, list) or len(words) > 40 or any(not isinstance(w, str) or not 2 <= len(w) <= 40 or "\n" in w for w in words):
        raise ProjectsError(f"{where}.words is a list of at most 40 short words or phrases")
    return Project(name, status, about, visibility, tuple(healthy), release_by, flow, every, tuple(watched), tuple(rules), day, module,
                   tuple(inferred), note, tool, tuple(files), shipped_by, workflow, place, arch, model, sandbox, test, minutes, uncounted,
                   folder.rstrip("/") if isinstance(folder, str) else "", tuple(w.strip().lower() for w in words), caches, charts, queue, qa_profile, qa_image)


MAX_LAB_CHARTS = 20


def _lab_charts(value, where: str) -> tuple:
    """`lab_charts:` read strictly: a mapping of a lab chart's name to the
    globs of the paths that go into the image it runs (1 to 20, valid)."""
    if not isinstance(value, dict) or len(value) > MAX_LAB_CHARTS:
        raise ProjectsError(f"{where} must map at most {MAX_LAB_CHARTS} lab charts to the paths that go into their image")
    found = []
    for chart, paths in value.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", str(chart)):
            raise ProjectsError(f"{where}: {str(chart)[:40]} is not a chart's name")
        paths = _list(paths, f"{where}.{chart}")
        if not 1 <= len(paths) <= 20 or not all(isinstance(p, str) and len(p) <= 200 and globs_mod.valid(p) for p in paths):
            raise ProjectsError(f"{where}.{chart} must be 1 to 20 valid globs")
        found.append((str(chart), tuple(paths)))
    return tuple(found)

def _caches(value, where: str) -> tuple:
    """`cache:` read strictly: a mapping of ecosystem to the folder that holds
    its lock file, a plain relative folder (no `..`, no absolute path)."""
    if not isinstance(value, (dict, list)) or (isinstance(value, list) and value) or len(value) > MAX_CACHES:
        raise ProjectsError(f"{where} must map at most {MAX_CACHES} ecosystems ({', '.join(CACHE_ECOSYSTEMS)}) to a folder")
    found = []
    for ecosystem, folder in (value.items() if isinstance(value, dict) else ()):
        if ecosystem not in CACHE_ECOSYSTEMS:
            raise ProjectsError(f"{where}: {str(ecosystem)[:20]} is not one of {', '.join(CACHE_ECOSYSTEMS)}")
        if (not isinstance(folder, str) or not re.fullmatch(r"\.|[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*", folder)
                or ".." in folder.split("/")):
            raise ProjectsError(f"{where}.{ecosystem} must be a folder of the repository, like . or web")
        found.append((ecosystem, folder))
    return tuple(found)


def parse(text: str) -> Registry:
    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as error:
        raise ProjectsError(f"projects.yml: {error}") from error
    extra = sorted(set(data) - {"projects"})
    if extra:
        raise ProjectsError(f"projects.yml: unknown key(s): {', '.join(extra)}")
    projects = data.get("projects")
    if not isinstance(projects, dict) or not projects:
        raise ProjectsError("projects.yml: `projects` must be a mapping of repository names")
    if len(projects) > MAX_PROJECTS:
        raise ProjectsError(f"projects.yml: at most {MAX_PROJECTS} projects")
    lowered = [name.lower() for name in projects]
    if len(set(lowered)) != len(lowered):
        raise ProjectsError("projects.yml: a repository is listed twice (names are compared without case)")
    registry = Registry(tuple(_project(name, entry) for name, entry in projects.items()))
    for project in registry.projects:
        if project.release_tool and registry.get(project.release_tool) is None:
            raise ProjectsError(f"projects.{project.name}.release_tool names no project in this file: {project.release_tool}")
    return registry


def trial_refusals(registry: Registry | None, trial_repos) -> list[str]:
    """What does not agree between business.yml `scope.trial_repos` and
    projects.yml: each trial repository is listed with `status: trial`, and
    only those (docs/how-it-works.md, "Trial repositories")."""
    named = {name.lower(): name for name in trial_repos}
    listed = {p.name.lower(): p for p in (registry.projects if registry else ())}
    out = [f"`scope.trial_repos` names {name}, which projects.yml does not list with `status: trial`"
           for key, name in sorted(named.items()) if key not in listed or listed[key].status != "trial"]
    out += [f"projects.yml lists {p.name} as `status: trial`, but business.yml `scope.trial_repos` does not name it"
            for key, p in sorted(listed.items()) if p.status == "trial" and key not in named]
    return out


def load(path: str | None = None) -> Registry | None:
    """This business's projects.yml, or None when it has none."""
    path = path or os.path.join(repo_root(), "projects.yml")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return parse(handle.read())


def rota(registry: Registry) -> dict[str, tuple[str, ...]]:
    """Each day (`mon`..`sun`) -> the kept projects whose keeper slot it is.
    A pinned `keeper_day` first; then every other kept project, in name
    order (case ignored), on the day with the fewest so far (the earliest
    such day on a tie). Deterministic: the same registry, the same days."""
    days: dict[str, list[str]] = {day: [] for day in DAYS}
    kept = sorted(registry.kept(), key=lambda p: p.name.lower())
    for project in kept:
        if project.keeper_day:
            days[project.keeper_day].append(project.name)
    for project in kept:
        if not project.keeper_day:
            day = min(DAYS, key=lambda d: (len(days[d]), DAYS.index(d)))
            days[day].append(project.name)
    return {day: tuple(names) for day, names in days.items()}


def day_of(registry: Registry, name: str) -> str:
    """The keeper's day for one project, or '' when it is not kept."""
    for day, names in rota(registry).items():
        if name in names:
            return day
    return ""


# ------------------------------------------------------- releases by a tool

_RELEASE_WORDS = re.compile(r"\b(?:release|version|changelog)", re.I)


def is_release_prep(ticket: dict, project: Project | None) -> bool:
    """Is this ticket the hand-made preparation of a release (a version bump,
    a changelog section) for a project whose release tool writes those files?
    A `release` kind, a declared path that is one of the tool's files, or a
    title, "why" or "Done when" that names one of them (as a word) and speaks
    of a release or a version."""
    if project is None or not project.release_tool:
        return False
    if ticket.get("kind") == "release":
        return True
    files = set(project.release_files)
    if any(str(path).lstrip("./") in files for path in ticket.get("paths") or []):
        return True
    text = " ".join(str(ticket.get(key) or "") for key in ("title", "why", "acceptance"))
    named = any(re.search(rf"(?<![A-Za-z0-9_./-]){re.escape(name)}(?![A-Za-z0-9_-])", text) for name in files)
    return named and bool(_RELEASE_WORDS.search(text))


def release_desk_item(ticket: dict, registry: Registry | None) -> dict | None:
    """The coordinator's desk item a hand-made release-prep ticket becomes,
    or None when the ticket is not one (`is_release_prep`). One item per
    release tool, whichever project the ticket was for: the tool's
    release-prepare workflow prepares every project it releases at once.
    Kind `release` (always a person's), no paths, no assignee: no ghost
    starts it, and it lands on the coordinator's desk. The shape of
    agentlib/ticketshape.py, with its person-facing fields written here."""
    if registry is None:
        return None
    project = registry.get(str(ticket.get("repo") or ""))
    if not is_release_prep(ticket, project):
        return None
    tool = registry.get(project.release_tool) or project
    together = sorted({p.name for p in registry.projects if p.release_tool and p.release_tool.lower() == tool.name.lower()}, key=str.lower)
    names = " and ".join(together) if len(together) <= 2 else ", ".join(together[:-1]) + " and " + together[-1]
    raised = " ".join(str(ticket.get("title") or "").split())[:100]
    return {
        "title": f"Run the release-prepare workflow for {tool.name}"[:120],
        "why": (f"A release of {names} looks due (proposed as \"{raised}\"). Their version and changelog are written by "
                f"{tool.name}'s release tool, never by hand, so this is one step for the coordinator, not ghost work. "
                f"How it releases: {tool.release_flow}")[:1000],
        "acceptance": f"Done when the coordinator has run {tool.name}'s release-prepare workflow and its release pull requests are open.",
        "kind": "release", "repo": tool.name, "size": 1, "evidence": list(ticket.get("evidence") or [])[:5],
        "paths": [], "goal": "", "module": tool.module, "labels": [], "estimate": "", "parent": "", "blocked_by": [], "due": "", "cycle": "",
        "assignee": "",
        "what": f"Start the next release of {names} by running the release-prepare workflow. It writes the version and the notes itself.",
        "if_accepted": "The coordinator runs the workflow. It opens the release pull requests; merging them tags and publishes the release.",
        "if_declined": "The merged changes stay unreleased until the next time a release is due. Nothing breaks.",
        "risk": "Small. One workflow run by a person; the release pull requests are reviewed like any change.",
        "risk_level": "low",
    }
