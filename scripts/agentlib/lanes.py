"""Which lane a run's jobs ask for (docs/how-it-works.md, "Lanes and
architectures").

A business's lab lane (`runners.lane`, the repository variable AGENT_LANE)
may land on a machine of either architecture once the lab widens it. A
second label, the amd64 lane, lands only on amd64 machines. It is the
repository variable AGENT_LANE_AMD64, and it is always `<runners.lane>-amd64`.

    the tick, the heartbeat, every scheduled job      runners.lane (either)
    a work or review run, repository `arch: any`      runners.lane (either)
    a work or review run, repository `arch: amd64`    AGENT_LANE_AMD64
    the author's model job, repository `arch: any`    AGENT_SHELL_ANY (either), else AGENT_SHELL
    every other model job                             AGENT_SHELL (unchanged)

With the shell pool's sets listed in business.yml (`runners.shells`: each
set's own label, its machine's architecture and how many runners it holds),
the planner picks the author's model job's set itself, for a repository of
the standard sandbox size: of the sets the repository's architecture may use
(an `arch: amd64` repository only amd64 sets), the one with the most free
room, that is its runners less the work runs in flight on it (`pick_shell`).
It passes the label as work.yml's input `shell`; the prepare job checks it
(`check_shell_input`). A shared label let GitHub fill one set while another
stood idle (3 Dec 2026: five jobs on snap at its maximum, one on construct,
six queued). No sets listed, and nothing changes.

AGENT_SHELL_ANY is the shell pool's second label, `<AGENT_SHELL>-any`: the
lab gives it to the shell's sets on machines of either architecture (the
shell on construct carries it too, so a job always has an amd64 place to go).
Unset, every model job asks for AGENT_SHELL as before.

`arch` is the repository's entry in projects.yml (agentlib/projects.py);
a repository not listed there, or a projects.yml that is missing or does not
load, is `amd64`. With AGENT_LANE_AMD64 unset nothing changes: every job asks
for the lane it asked for before this module existed.

A public repository whose business names a runner of its own for public
repositories (`runners.public`, a GitHub-hosted one, say) keeps it: only the
lab lane is widened.

Standard library only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import projects as projects_mod

__all__ = ["ENV", "SHELL_ANY_ENV", "SIZES_ENV", "check_shell_sizes", "shell_label", "LaneError", "Lanes", "amd64_label", "check_amd64", "check_shell_any", "load", "model_shell", "of",
           "shell_any_label", "pick_shell", "check_shell_input", "shell_room"]

ENV = "AGENT_LANE_AMD64"
SHELL_ANY_ENV = "AGENT_SHELL_ANY"


class LaneError(ValueError):
    pass


def amd64_label(lane: str) -> str:
    """The one value AGENT_LANE_AMD64 may hold for a business's lane."""
    return f"{lane}-amd64"


def check_amd64(cfg, value: str) -> str:
    """AGENT_LANE_AMD64 as set: '' (unset) or exactly `<runners.lane>-amd64`.
    Anything else is a mistake that could send runs to another pool, so it
    stops the job that reads it."""
    value = (value or "").strip()
    if value and value != amd64_label(cfg.lane):
        raise LaneError(f"repository variable {ENV} is `{value}`, but for the lane `{cfg.lane}` it can only be `{amd64_label(cfg.lane)}` "
                        "(or unset). Set it to that, or remove it.")
    return value


def shell_any_label(shell: str) -> str:
    """The one value AGENT_SHELL_ANY may hold for a shell pool's label."""
    return f"{shell}-any"


def check_shell_any(shell: str, value: str) -> str:
    """AGENT_SHELL_ANY as set: '' (unset) or exactly `<AGENT_SHELL>-any`.
    Anything else could send a model job to another pool (or, without a
    shell pool, off the lane), so it stops the job that reads it."""
    shell, value = (shell or "").strip(), (value or "").strip()
    if value and not shell:
        raise LaneError(f"repository variable {SHELL_ANY_ENV} is `{value}`, but AGENT_SHELL is unset: the wide shell label is the shell "
                        "pool's second label. Set AGENT_SHELL, or remove it.")
    if value and value != shell_any_label(shell):
        raise LaneError(f"repository variable {SHELL_ANY_ENV} is `{value}`, but for the shell pool `{shell}` it can only be "
                        f"`{shell_any_label(shell)}` (or unset). Set it to that, or remove it.")
    return value


SIZES_ENV = "AGENT_SHELL_SIZES"
_SIZE_SUFFIX = {"small": "-small", "standard": "", "large": "-large"}


def check_shell_sizes(shell: str, value: str) -> tuple:
    """AGENT_SHELL_SIZES as set: '' or space-separated labels, each the shell
    pool's label plus `-small` or `-large`, optionally with `-any` after it.
    Anything else stops the job that reads it, as AGENT_SHELL_ANY does."""
    shell, labels = (shell or "").strip(), tuple((value or "").split())
    if labels and not shell:
        raise LaneError(f"repository variable {SIZES_ENV} is set, but AGENT_SHELL is unset: the sizes are the shell pool's own sets. "
                        "Set AGENT_SHELL, or remove it.")
    for label in labels:
        if label not in {shell + size + wide for size in ("-small", "-large") for wide in ("", "-any")}:
            raise LaneError(f"repository variable {SIZES_ENV} names `{label}`: each label must be `{shell}-small` or `{shell}-large`, "
                            "optionally followed by `-any`.")
    return labels


def shell_label(arch: str, sandbox: str, shell: str, shell_any: str = "", sizes: tuple = ()) -> str:
    """The label the author's model job asks for: the shell pool's set of
    the repository's size (`sandbox` in projects.yml) and, for an `arch: any`
    repository, its wide label, from the labels the lab has (AGENT_SHELL,
    AGENT_SHELL_ANY, AGENT_SHELL_SIZES). A size the lab has no set for falls
    back to the standard set; `any` falls back to amd64. '' without a shell
    pool: the run's lane."""
    shell = (shell or "").strip()
    if not shell:
        return ""
    have = {shell} | ({shell_any} if shell_any else set()) | set(sizes)
    suffix = _SIZE_SUFFIX.get(sandbox, "")
    for want in ((shell + suffix + "-any") if arch == "any" else None, shell + suffix,
                 (shell + "-any") if arch == "any" else None, shell):
        if want and want in have:
            return want
    return shell


def model_shell(arch: str, shell: str, shell_any: str) -> str:
    """The label the author's model job asks for, as work.yml's expression
    `needs.prepare.outputs.arch == 'any' && vars.AGENT_SHELL_ANY ||
    vars.AGENT_SHELL || inputs.runner` chooses it ('' here: the run's lane)."""
    return (shell_any if arch == "any" and shell_any else "") or shell or ""


def _usable(sets, arch: str) -> list:
    """The sets a run of a repository of this `arch` may use: every set for
    `any`, the amd64 sets for anything else."""
    return [s for s in sets if arch == "any" or s.arch == "amd64"]


def shell_room(sets, busy: dict) -> dict:
    """Each set's free room: its runners less the work runs in flight on it
    (`busy`: label -> count). Negative when more were sent than it holds."""
    return {s.label: s.runners - int(busy.get(s.label, 0)) for s in sets}


def pick_shell(sets, arch: str, sandbox: str, busy: dict) -> str:
    """The set the author's model job of a run should ask for, by its own
    label: of the sets this `arch` may use, the one with the most free room,
    the first listed on a tie. A full set is passed over while another has
    room; when every one is full, the least over its room is still the
    answer (the run waits there, never on a shared label). '' (the label as
    before) without sets for it, or for a sandbox size other than standard:
    the size sets keep their own labels (`shell_label`)."""
    if sandbox not in ("", "standard"):
        return ""
    usable = _usable(sets, arch)
    if not usable:
        return ""
    room = shell_room(usable, busy)
    best = max(usable, key=lambda s: (room[s.label], -usable.index(s)))
    return best.label


def check_shell_input(sets, value: str, arch: str) -> str:
    """work.yml's input `shell` as given: '' (the label as before), or the
    label of one of business.yml's sets that a repository of this `arch` may
    use. Anything else could send a model job to a machine it must not run
    on (another pool, or arm64 for an amd64 repository), so it stops the job
    that reads it."""
    value = (value or "").strip()
    if not value:
        return ""
    by_label = {s.label: s for s in sets}
    if value not in by_label:
        named = ", ".join(f"`{s.label}`" for s in sets) or "none"
        raise LaneError(f"input `shell` is `{value}`, which is not one of the shell sets in business.yml's `runners.shells` ({named}).")
    if by_label[value] not in _usable(sets, arch):
        raise LaneError(f"input `shell` is `{value}`, an {by_label[value].arch} set, but the repository is `arch: {arch}`: "
                        "only an `arch: any` repository runs on another architecture.")
    return value


@dataclass(frozen=True)
class Lanes:
    """The lanes one job knows of. `amd64` is '' when AGENT_LANE_AMD64 is
    unset; `any` holds the lowercased names of the repositories projects.yml
    marks `arch: any`."""
    lane: str
    public: str
    amd64: str = ""
    any: frozenset = field(default_factory=frozenset)
    # Why every name is amd64 although projects.yml may say otherwise ('' if it loaded).
    unread: str = ""
    # Each repository's preferred model family from projects.yml (`model`), lowercased names.
    models: dict = field(default_factory=dict)
    # Each repository's work sandbox size when not `standard` (`sandbox`), lowercased names.
    sandboxes: dict = field(default_factory=dict)

    def sandbox(self, name: str) -> str:
        return self.sandboxes.get((name or "").lower(), projects_mod.DEFAULT_SANDBOX)

    def model(self, name: str) -> str:
        return self.models.get((name or "").lower(), "")

    def arch(self, name: str) -> str:
        return "any" if (name or "").lower() in self.any else projects_mod.DEFAULT_ARCH

    def held(self, name: str) -> bool:
        """Are this repository's lab-lane jobs held to the amd64 lane?"""
        return bool(self.amd64) and self.arch(name) != "any"

    def runner(self, name: str, public: bool) -> str:
        """The lane of a work run's own jobs (prepare, verify, finish, the
        author's ticket job; the model's job too when AGENT_SHELL is unset):
        `runners.public` for a public repository when the business names a
        runner of its own there, else the lab lane, held to amd64 when
        `held`."""
        if public and self.public != self.lane:
            return self.public
        return self.review_runner(name)

    def review_runner(self, name: str) -> str:
        """The lane of a review run's jobs and of a work run's review jobs:
        always the lab lane (the reviewers are reached from there), held to
        amd64 like the run's other jobs. They read text only, but they
        belong to a run of that repository, and a run of an amd64
        repository stays on amd64 machines."""
        return self.amd64 if self.held(name) else self.lane

    def allowed(self, expected: str) -> set:
        """The runners a job may find itself on when `expected` is the
        runner this module chose now: that one, and the amd64 lane in place
        of the wide one (it is only ever narrower: a run started while
        AGENT_LANE_AMD64 was set, read after it was removed)."""
        return {expected} | ({amd64_label(self.lane)} if expected == self.lane else set())

    def why(self, name: str) -> str:
        """The run summary's line for a run held to the amd64 lane."""
        if self.unread:
            return (f"Held to amd64: `{name}` is treated as `arch: amd64` because projects.yml could not be read ({self.unread}). "
                    "Every repository is, until it loads.")
        return (f"Held to amd64: `{name}` is `arch: amd64` in projects.yml (the default for a repository that does not say). "
                "Set `arch: any` there once a run of it has passed on arm64.")


def of(cfg, amd64: str = "", registry=None, unread: str = "") -> Lanes:
    """The lanes for a business file, an AGENT_LANE_AMD64 value (checked)
    and a project registry (None: every repository is amd64)."""
    names = frozenset(p.name.lower() for p in (registry.projects if registry is not None else ()) if p.arch == "any")
    models = {p.name.lower(): p.model for p in (registry.projects if registry is not None else ()) if getattr(p, "model", "")}
    sandboxes = {p.name.lower(): p.sandbox for p in (registry.projects if registry is not None else ())
                 if getattr(p, "sandbox", projects_mod.DEFAULT_SANDBOX) != projects_mod.DEFAULT_SANDBOX}
    return Lanes(lane=cfg.lane, public=cfg.public_runner, amd64=check_amd64(cfg, amd64), any=names, unread=unread, models=models,
                 sandboxes=sandboxes)


def load(cfg, environ=None, path: str | None = None) -> Lanes:
    """The lanes as a job in the control repository sees them: the variable
    from its environment, projects.yml from its checkout. A projects.yml that
    does not load makes every repository amd64 (`unread` says why), never a
    failed job: that is the safe side."""
    environ = os.environ if environ is None else environ
    amd64 = environ.get(ENV, "")
    try:
        registry = projects_mod.load(path)
        unread = ""
    except (projects_mod.ProjectsError, OSError) as error:
        registry, unread = None, str(error)[:200]
    return of(cfg, amd64, registry, unread)
