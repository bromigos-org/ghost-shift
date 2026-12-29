"""Which model, and at what effort, a ticket's writer runs on (ticket 74:
ticket 421 the workflow's inputs, ticket 422 the ticket's choice).

A ticket names them with two labels: `model:<name>` and `effort:<level>`
(`model:claude`, `model:gpt` and `model:lab` stay the family labels the
planner reads as before). The planner reads them for the family it chose
(`pick`); anything not on this module's allowed lists for that family is
left out, so the run gets the business's default. The work workflow takes
them as its inputs `model` and `effort` and refuses anything else
(`refusal`, read by work.py `read_inputs` in every job), and the start
line's digest binds them like every other input (agentlib/starts.py
`inputs_digest`). The reviewers' models never come from here.

The allowed lists (their values are routing.yml's `writer_choice`,
agentlib/routingrules.py):

  claude  Claude Code's own model names (`MODELS_CLAUDE`) and business.yml's
          `agent_model`; every Claude Code effort level (`EFFORTS_CLAUDE`).
  gpt     business.yml's `work_gpt.model` and `work_gpt.fallback_models`;
          Codex's reasoning efforts (`EFFORTS_CODEX`) when Codex is the
          harness, none through OpenCode.
  lab     none: the lab's one model, at its own setting.

Each choice names the rule that fired (`pick_rule`): `ticket_model`,
`ticket_effort`, `specialist` (the ghost's own, business.yml
`writers.specialists`) or `default` (routing.yml `writer_choice.rules`).

Standard library only.
"""

from __future__ import annotations

from . import markers, routingrules

__all__ = ["MODELS_CLAUDE", "EFFORTS_CLAUDE", "EFFORTS_CODEX", "models", "efforts", "refusal", "pick", "pick_rule", "from_labels"]

_CHOICE = routingrules.RULES["writer_choice"]
# Claude Code's `--model` names for the newest model of each size.
MODELS_CLAUDE = _CHOICE["claude_models"]
# Claude Code's `--effort` levels.
EFFORTS_CLAUDE = _CHOICE["claude_efforts"]
# Codex's `model_reasoning_effort` values a writer may be given.
EFFORTS_CODEX = _CHOICE["codex_efforts"]

MODEL_PREFIX = "model:"
EFFORT_PREFIX = "effort:"


def models(cfg, family: str) -> tuple:
    """The models a ticket may name for a run of `family`."""
    family = family or "claude"
    if family == "claude":
        return tuple(dict.fromkeys(m for m in (*MODELS_CLAUDE, getattr(cfg, "agent_model", "") or "") if m))
    if family == "gpt":
        return tuple(dict.fromkeys(m for m in (getattr(cfg, "work_gpt_model", "") or "", *(getattr(cfg, "work_gpt_fallback_models", ()) or ())) if m))
    return ()


def efforts(cfg, family: str) -> tuple:
    """The effort levels a ticket may name for a run of `family`."""
    family = family or "claude"
    if family == "claude":
        return EFFORTS_CLAUDE
    if family == "gpt" and (getattr(cfg, "work_gpt_harness", "codex") or "codex") == "codex":
        return EFFORTS_CODEX
    return ()


def refusal(cfg, family: str, model: str, effort: str) -> str:
    """Why the workflow refuses these inputs, or "" when it takes them. An
    empty model or effort is always taken: it is the default."""
    family = family or "claude"
    if family not in markers.FAMILIES:
        return f"unknown family {family!r}"
    if model and model not in models(cfg, family):
        allowed = models(cfg, family)
        return (f"input `model` must be empty or one of: {', '.join(allowed)} (for the {family} family)" if allowed
                else f"input `model` must be empty for the {family} family")
    if effort and effort not in efforts(cfg, family):
        allowed = efforts(cfg, family)
        return (f"input `effort` must be empty or one of: {', '.join(allowed)} (for the {family} family)" if allowed
                else f"input `effort` must be empty for the {family} family")
    return ""


def from_labels(labels) -> tuple[str, str]:
    """The model and effort a ticket's labels name, before any check: "" for
    none, and "" when it names more than one (two choices are no choice).
    The family labels (`model:claude`, `model:gpt`, `model:lab`) are not
    models."""
    names = {str(label or "") for label in labels or ()}
    chosen = sorted({n[len(MODEL_PREFIX):] for n in names if n.startswith(MODEL_PREFIX)} - set(markers.FAMILIES))
    level = sorted({n[len(EFFORT_PREFIX):] for n in names if n.startswith(EFFORT_PREFIX)})
    return (chosen[0] if len(chosen) == 1 else "", level[0] if len(level) == 1 else "")


def pick(cfg, family: str, labels, specialist=None) -> dict:
    """What the planner hands the run for a ticket with these labels, written
    by `family`: {"model": ..., "effort": ...}, each only when the ticket
    names one on the allowed list for that family. Unknown, ambiguous or not
    for this family: left out, so the run gets the default."""
    return pick_rule(cfg, family, labels, specialist)[0]


def pick_rule(cfg, family: str, labels, specialist=None) -> tuple[dict, str]:
    """`pick`, and the rule that fired, by its id in routing.yml
    `writer_choice.rules`: `ticket_model` (with or without an effort),
    `ticket_effort` (an effort alone), `specialist` (neither, and the ghost's
    own entry of `writers.specialists` names one for this family), or
    `default`. A ticket that names only one of the two keeps the specialist's
    other one out: its labels are the whole choice."""
    model, effort = from_labels(labels)
    out = {}
    if model and model in models(cfg, family):
        out["model"] = model
    if effort and effort in efforts(cfg, family):
        out["effort"] = effort
    if not out and specialist is not None:
        model, effort = specialist.models.get(family or "claude", ""), specialist.efforts.get(family or "claude", "")
        own = {**({"model": model} if model in models(cfg, family) else {}), **({"effort": effort} if effort in efforts(cfg, family) else {})}
        if own:
            return own, "specialist"
    return out, "ticket_model" if "model" in out else "ticket_effort" if out else "default"
