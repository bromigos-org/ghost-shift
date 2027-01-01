"""Which family a model is of, for the lead's second readings (docs/lead.md,
"One reading is not two").

A decision of the lead rests on two readings: the local model's and the
frontier's. The frontier chain can end on the lab's own model (lab-infra
helm/lead `frontierModels`: lead-main, then Claude, then hive), and the
gateway can serve a request with another model than the one asked for. So
the frontier's answer counts as a second reading only when the model that
really answered, as the gateway's reply names it, is known and of another
family than the local model. Anything else (no name in the reply, a name
nobody here knows, the local model itself, a model of its family) is one
reading.

The one place the lead knows families. The engine's own rule for reviewers
is scripts/agentlib/verdict.py `model_family`; the lab's is lab-infra
helm/lead/tests/test_family_rule.py, which reads the gateway's routes. The
lead's image carries neither, so this keeps its own small copy: the
gateway's route names that say nothing of the model behind them, then the
names' own words.
"""

from __future__ import annotations

import re

__all__ = ["FAMILIES", "ROUTES", "family", "second_reading"]

FAMILIES = ("gpt", "claude", "gemini", "lab")

# The gateway's names whose words do not say the model (lab-infra
# helm/litellm-wrapper values.yaml `model_list`), as of 2026-12-22.
ROUTES = {
    "hive": "lab",                    # the lab's Qwen 3.8 Flash Next, or Qwen 3.5 9B when that is down
    "nemotron-lightning-30b": "lab",  # served by the same Qwen
    "lead-main": "gpt",               # GPT-6.3 Astra on the ChatGPT plan (lab-infra#1821)
    "plan-review": "gpt",
    "vector-brain": "gpt",
    "vector-plan": "gpt",
}

# Providers' prefixes the gateway or a reply may put before a model's own
# name (`chatgpt/gpt-6.3-astra`, `github_copilot/claude-opus-5.5`,
# `openai/nvidia/Qwen3.8-Flash-Next-NVFP4`), and the Copilot plan's
# `copilot-` before its routes: these are words like any other, and say a
# family only where they are one's own (`chatgpt`, `anthropic`, `gemini`).
# Each family's words anywhere in the whole name, prefixes included (after a
# start, `/`, `-`, `_` or `.`), so a name with two families' words is seen to
# have both. `openai/` says nothing: the gateway puts it before the lab's
# models too.
_BY_NAME = (
    # Whole words only: `gpt` then a separator, a digit or the end (`gptq`, a way of packing any model, is not GPT);
    # `o` and one or two digits as a word of its own (o3, o4-mini); `claude`, `anthropic`, `gemini` as words (not `claudette`).
    # A provider's name before a `/` (`chatgpt/`, `anthropic/`, `gemini/`) is not a model's: `chatgpt/mystery` names nobody.
    ("gpt", re.compile(r"(?:^|[/_.-])(?:(?:gpt|codex)(?:[_.-]|[0-9]|$)|chatgpt(?:[_.-]|$)|o[0-9]{1,2}(?:[_.-]|$))", re.IGNORECASE)),
    ("claude", re.compile(r"(?:^|[/_.-])claude(?:[_.-]|$)", re.IGNORECASE)),
    ("gemini", re.compile(r"(?:^|[/_.-])gemini(?:[_.-]|$)", re.IGNORECASE)),
    # The lab's own models and their makers' names on the gateway. Any Qwen or
    # Nemotron counts as the lab's, wherever it runs: of the local model's
    # family, never a second reading of it. As words too (`qwen3.8-…`, not `archive`).
    # A maker's name before a slash (`nvidia/`) alone names no model: `nvidia/mystery` is nobody's.
    ("lab", re.compile(r"(?:^|[/_.-])(?:qwen[0-9a-z.]*|nemotron[0-9a-z.]*)(?:[/_.-]|$)", re.IGNORECASE)),
)


# Providers that serve one family only: before a `/`, their name never makes a
# model theirs (`chatgpt/mystery` is nobody's), but a model of another family
# behind it (`gemini/gpt-6.3`) could be either, so it is unknown.
_PROVIDER_FAMILY = {"chatgpt": "gpt", "gpt": "gpt", "codex": "gpt", "openai-gpt": "gpt", "anthropic": "claude", "claude": "claude",
                    "gemini": "gemini", "google": "gemini"}
# The providers' prefixes a reply may put before a route's name (`openai/hive`).
_PROVIDER = re.compile(r"^(?:(?:openai|chatgpt|github_copilot|hosted_vllm|vllm)/)+", re.IGNORECASE)


def family(model: str) -> str:
    """`gpt`, `claude`, `gemini`, `lab`, or `unknown` (an empty name, one
    nobody here knows, or one whose words say two families). A route's
    name says its family only as the whole name, behind a provider's
    prefix at most; inside another name (`mystery-hive-x`,
    `lead-main/claude-…`) it makes the name unknown."""
    name = (model or "").strip()
    if not name:
        return "unknown"
    found = {known for known, words in _BY_NAME if words.search(name)}
    bare = _PROVIDER.sub("", name).lower()
    for route, known in ROUTES.items():
        if bare == route:
            found.add(known)
        elif re.search(r"(?:^|[/_.-])" + re.escape(route) + r"(?:[/_.-]|$)", name, re.IGNORECASE):
            found.add("unknown")
    model_part = name.split("/")[-1]
    of_model = {known for known, words in _BY_NAME if words.search(model_part)} | ({ROUTES[bare]} if bare in ROUTES else set())
    for provider in name.split("/")[:-1]:
        # A family a provider's part names (`chatgpt`, `copilot-claude`) that the model's own part does not: either could be behind it.
        said = {known for known, words in _BY_NAME if words.search(provider)} | ({_PROVIDER_FAMILY[provider.lower()]} if provider.lower() in _PROVIDER_FAMILY else set())
        if said - of_model:
            found.add("unknown")
    # Exactly one family's words, or none is known: a name with two (`gpt-qwen…`, `gemini/gpt-6.3`) could be either.
    return found.pop() if len(found) == 1 else "unknown"


def second_reading(local_model: str, answered: str) -> bool:
    """Whether an answer from `answered` (the model the gateway's reply
    names) is a reading independent of the local model's: True only when
    both families are known and differ. Fails safe: an empty or unknown
    name, the local model itself, or its family, is one reading."""
    mine, theirs = family(local_model), family(answered)
    return "unknown" not in (mine, theirs) and mine != theirs
