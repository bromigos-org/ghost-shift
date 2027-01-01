"""The owned harness's tool traits, as a spec with a reference checker.

Every tool the owned harness registers carries three boolean traits:
`read_only`, `destructive` and `parallel_safe` (scripts/agentlib/harness-tool-traits.json,
docs/harness-tool-traits.md). This module is the spec's reference: it says
what a registry must hold and shows the three uses the traits exist for.
Nothing calls it yet. The owned runtime is not in this repository, and
neither the OpenCode layer (agentlib/opencode_cli.py) nor any ghost's run
reads it: it is not enforced anywhere until the harness imports it.

- `check_registry` refuses a registry with a tool whose traits are missing,
  unknown, not booleans, or both read-only and destructive.
- `offered` is the tool list for a job: a read-only job gets only read-only
  tools.
- `destructive_gate` lets a destructive call run only with a person's yes
  (policy `confirm`) or once its log line is written (policy `log`).
- `batches` dispatches together only consecutive calls of parallel-safe
  tools; every other call runs alone, in order.

Standard library only.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence

__all__ = ["TRAITS", "SPEC_PATH", "TraitError", "load_spec", "check_registry", "offered", "destructive_gate", "batches"]

TRAITS = ("read_only", "destructive", "parallel_safe")
SPEC_PATH = os.path.join(os.path.dirname(__file__), "harness-tool-traits.json")
POLICIES = ("confirm", "log")


class TraitError(ValueError):
    """A registry, a job or a call the spec refuses."""


def load_spec(path: str = SPEC_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def check_registry(entries: Iterable[Mapping]) -> dict[str, dict[str, bool]]:
    """Each tool's traits by name, or TraitError naming every entry that is wrong."""
    registry: dict[str, dict[str, bool]] = {}
    problems: list[str] = []
    for index, entry in enumerate(entries):
        name = entry.get("name") if isinstance(entry, Mapping) else None
        if not isinstance(name, str) or not name.strip():
            problems.append(f"entry {index}: no name")
            continue
        if name in registry:
            problems.append(f"{name}: registered twice")
            continue
        traits = entry.get("traits")
        if not isinstance(traits, Mapping):
            problems.append(f"{name}: no traits")
            continue
        missing = [t for t in TRAITS if t not in traits]
        unknown = sorted(k for k in traits if k not in TRAITS)
        # bool only: 0 and 1 are ints, and a string "false" is true in a test.
        wrong = [t for t in TRAITS if t in traits and type(traits[t]) is not bool]
        if missing:
            problems.append(f"{name}: missing {', '.join(missing)}")
        if unknown:
            problems.append(f"{name}: unknown {', '.join(map(str, unknown))}")
        if wrong:
            problems.append(f"{name}: not a boolean: {', '.join(wrong)}")
        if missing or unknown or wrong:
            continue
        if traits["read_only"] and traits["destructive"]:
            problems.append(f"{name}: read_only and destructive at once")
            continue
        registry[name] = {t: traits[t] for t in TRAITS}
    if problems:
        raise TraitError("; ".join(problems))
    return registry


def _traits(registry: Mapping[str, Mapping[str, bool]], tool: str) -> Mapping[str, bool]:
    if tool not in registry:
        raise TraitError(f"{tool}: not registered")
    return registry[tool]


def offered(registry: Mapping[str, Mapping[str, bool]], read_only_job: bool) -> list[str]:
    """The tools a job is offered, sorted: only read-only ones for a read-only job."""
    return sorted(name for name, traits in registry.items() if traits["read_only"] or not read_only_job)


def destructive_gate(registry: Mapping[str, Mapping[str, bool]], tool: str, policy: str,
                     confirmed: bool = False, log: Callable[[str], None] | None = None) -> bool:
    """Whether a call may run. A non-destructive tool runs; a destructive one only
    with a person's yes (`confirm`) or after `log` wrote its line (`log`).
    A log that raises refuses the call: it never runs unlogged."""
    if policy not in POLICIES:
        raise TraitError(f"{policy}: no such destructive-call policy")
    if not _traits(registry, tool)["destructive"]:
        return True
    if policy == "confirm":
        return confirmed is True
    if log is None:
        return False
    try:
        log(f"destructive call: {tool}")
    except Exception:
        return False
    return True


def batches(registry: Mapping[str, Mapping[str, bool]], calls: Sequence[str]) -> list[list[str]]:
    """Calls in dispatch order: a run of consecutive parallel-safe calls is one
    batch; any other call is a batch of its own, so it never overlaps another."""
    out: list[list[str]] = []
    open_batch = False
    for tool in calls:
        if _traits(registry, tool)["parallel_safe"]:
            if open_batch:
                out[-1].append(tool)
            else:
                out.append([tool])
                open_batch = True
        else:
            out.append([tool])
            open_batch = False
    return out
