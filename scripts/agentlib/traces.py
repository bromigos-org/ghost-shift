"""What a run spent, call by call, to the lab's trace store (the related change,
the related change; infrastructure docs/traces.md).

One root span per ticket attempt or job run, and under it what the run's
model used, so a ticket's, a ghost's or a model's cost is a sum in the
store. A run on Claude Code sends a span per model call (its own telemetry
under the run's `traceparent`, `call_env`), and its totals stay on a plain
span that is never counted; any other run sends one generation with the
CLI's token totals. The spans go as OTLP over
HTTP (JSON) to the trace store's collector (business.yml `traces.endpoint`),
which strips prompts, tool arguments and credential-shaped values before
Langfuse stores anything; nothing here sends a prompt or an answer anyway.

Every span carries the same tags (Langfuse filters on trace-level
attributes only when every span has them): company, project, ghost,
schedule, workflow, ticket, attempt, writer family, the plan that paid,
and the model asked for.

Tracing never stops a run: an export that fails is a line in the log.
Standard library only.
"""

from __future__ import annotations

import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["Trace", "tags", "company_slug", "run_trace_id", "usage_attrs", "totals_attrs", "call_env", "plan_of", "family_of", "export", "WORKFLOWS", "FAMILIES"]

WORKFLOWS = ("work", "review", "schedule", "lead", "desk", "tick")
FAMILIES = ("claude", "gpt", "lab", "gemini", "")
TIMEOUT = 5
_TAG = re.compile(r"[^A-Za-z0-9._#:/@-]")
_KEYS = ("company", "project", "ghost", "schedule", "workflow", "ticket", "attempt", "family", "plan", "model")


def _clean(value) -> str:
    return _TAG.sub("", str(value or ""))[:120]


def company_slug(name: str) -> str:
    """The business as the broker and the session store name it (its tenant)."""
    return "".join(c if c.isalnum() and c.isascii() else "-" for c in str(name or "").lower()).strip("-")


def run_trace_id(company: str, run_id) -> str:
    """A work run's trace id, from the business and the GitHub run alone, so
    whoever knows the run (its review line's `run=`, its merged line's
    `work=`) names its trace without asking the store: the broker writes the
    run's quality scores there (broker/tracesread.py `run_trace_id`, the same
    words), and a business can only ever name its own runs' traces."""
    import hashlib

    return hashlib.sha256(f"run|{company_slug(company)}|{int(run_id)}".encode()).hexdigest()[:32]


def tags(**fields) -> dict:
    """The attributes every span of a run carries, from the run's facts:
    company, project, ghost, schedule, workflow, ticket (`repo#n`), attempt,
    family (the writer's model family), plan (what paid: claude-max,
    chatgpt, copilot, lab, api) and model (asked for). Empty facts are left
    out. The ticket is the session, so a ticket's attempts are one session
    in the store."""
    unknown = set(fields) - set(_KEYS)
    if unknown:
        raise ValueError(f"unknown trace tags: {', '.join(sorted(unknown))}")
    facts = {k: _clean(v) for k, v in fields.items() if _clean(v)}
    if "company" in facts:
        # The business as the broker and the session store name it (its tenant):
        # the broker reads a business's usage by exactly this tag (broker/tracesread.py).
        facts["company"] = company_slug(facts["company"])
    out: dict = {f"langfuse.trace.metadata.{k}": v for k, v in facts.items()}
    out["langfuse.trace.tags"] = [f"{k}:{facts[k]}" for k in ("company", "project", "ghost", "schedule", "workflow", "family", "plan") if k in facts]
    if "ticket" in facts:
        out["langfuse.session.id"] = facts["ticket"]
    # The model stays metadata here: a span with gen_ai.request.model is a
    # generation to the store, and only the spans that used the model are.
    return out


def plan_of(family: str, model: str = "") -> str:
    """What paid for a run's model calls, from its writer family and model:
    the Claude subscription, the ChatGPT plan or the Copilot plan through
    the gateway, or the lab's own GPUs."""
    if family == "lab":
        return "lab"
    if str(model).startswith("copilot-"):
        return "copilot"
    if family in ("gpt", "gemini"):
        return "chatgpt"
    return "claude-max"


def family_of(model: str, known: dict | None = None) -> str:
    """A model's family: business.yml's own word for it (review.model_families),
    else what its name says, else ''."""
    if known and model in known:
        return str(known[model])
    name = str(model or "").lower()
    for word, family in (("claude", "claude"), ("gpt", "gpt"), ("gemini", "gemini"), ("hive", "lab"), ("qwen", "lab")):
        if word in name:
            return family
    return ""


def usage_attrs(model: str, tokens: dict | None, cache_apart: bool = False) -> dict:
    """A generation's model and token counts, in the conventions Langfuse
    reads (gen_ai.*); {} without counts. Langfuse takes the input count to
    hold the cache reads and writes, and takes them back out (OpenAI's way,
    and the gateway's); Claude's own count leaves them out. `cache_apart`:
    the counts are Claude's, so the input given is input plus cache (checked
    against Langfuse 4.80.0: without it a Claude run's input became 0)."""
    if not isinstance(tokens, dict) or not tokens:
        return {}
    out = {"langfuse.observation.type": "generation", "gen_ai.request.model": _clean(model), "gen_ai.response.model": _clean(model)}
    for ours, theirs in (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_input_tokens"),
                         ("cache_write", "cache_creation_input_tokens"), ("reasoning", "reasoning_tokens")):
        # The gateway's Responses answers say `cached` for cache reads (agentlib/responses.py `usage_of`).
        value = tokens.get(ours, tokens.get(theirs, tokens.get("cached") if ours == "cache_read" else None))
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[f"gen_ai.usage.{theirs}"] = value
    if cache_apart and "gen_ai.usage.input_tokens" in out:
        out["gen_ai.usage.input_tokens"] += out.get("gen_ai.usage.cache_read_input_tokens", 0) + out.get("gen_ai.usage.cache_creation_input_tokens", 0)
    return out


def totals_attrs(tokens: dict | None) -> dict:
    """A run's token totals as plain attributes of a span that is not a
    generation: when its model's calls send their own spans (Claude Code's
    telemetry, `call_env`), the totals stay for reading and are never
    counted again."""
    if not isinstance(tokens, dict):
        return {}
    return {f"run.tokens.{k}": v for k, v in tokens.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def call_env(trace: "Trace", endpoint: str) -> dict:
    """The environment that has Claude Code send a span for each model call
    (its OpenTelemetry traces, beta) under the run's root span, to the same
    collector. The run's tags go as resource attributes (`run.*`): the
    collector sets them on every span of the source, and turns Claude
    Code's token counts into the ones Langfuse prices (infrastructure
    helm/traces collector-config.yaml, `transform/run`). Prompts, tool input
    and tool content stay off (Claude Code's defaults; never set here); no
    metrics or logs leave."""
    facts = {k[len("langfuse.trace.metadata."):]: v for k, v in trace.attrs.items() if k.startswith("langfuse.trace.metadata.")}
    resource = {f"run.{k}": _clean(v) for k, v in facts.items() if _clean(v) and k != "model"}
    resource["run.tags"] = "|".join(trace.attrs.get("langfuse.trace.tags") or [])
    return {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_METRICS_EXPORTER": "none",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint.rstrip('/')}/v1/traces",
        "OTEL_METRICS_INCLUDE_ACCOUNT_UUID": "false",
        "OTEL_RESOURCE_ATTRIBUTES": ",".join(f"{k}={v}" for k, v in resource.items() if v),
        "TRACEPARENT": trace.traceparent,
    }


def _value(value) -> dict:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_value(v) for v in value]}}
    return {"stringValue": str(value)}


def _attributes(attrs: dict) -> list:
    return [{"key": k, "value": _value(v)} for k, v in attrs.items() if v is not None and v != ""]


class Trace:
    """One run's root span: its ids, when it began, its tags."""

    def __init__(self, name: str, attrs: dict, trace_id: str = "", span_id: str = "", now=time.time_ns):
        self.trace_id = trace_id or secrets.token_hex(16)
        self.span_id = span_id or secrets.token_hex(8)
        self.name, self.attrs, self.now = name[:200], dict(attrs), now
        self.start = now()
        self.children: list = []

    @property
    def traceparent(self) -> str:
        """The W3C traceparent of the root span, for a child process or a call."""
        return f"00-{self.trace_id}-{self.span_id}-01"

    def header(self) -> dict:
        return {"traceparent": self.traceparent}

    def child(self, name: str, attrs: dict, start_ns: int, end_ns: int, ok: bool = True) -> None:
        """A span under the root (a model call the engine made itself), with
        the run's tags and its own (model, tokens), never a prompt."""
        self.children.append(self._span(secrets.token_hex(8), self.span_id, name, {**self.attrs, **attrs}, start_ns, end_ns, ok))

    def _span(self, span_id: str, parent: str, name: str, attrs: dict, start: int, end: int, ok: bool) -> dict:
        span = {"traceId": self.trace_id, "spanId": span_id, "name": name[:200], "kind": 1, "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(max(end, start)), "attributes": _attributes(attrs), "status": {"code": 1 if ok else 2}}
        if parent:
            span["parentSpanId"] = parent
        return span

    def finish(self, outcome: str, ok: bool = True, **extra) -> list:
        """The root span, ended now with its outcome, and its children."""
        attrs = {**self.attrs, "run.outcome": _clean(outcome)[:60], **{f"run.{k}": v for k, v in extra.items() if v is not None}}
        return [self._span(self.span_id, "", self.name, {**attrs, "langfuse.trace.name": self.name}, self.start, self.now(), ok)] + self.children


def export(endpoint: str, spans: list, service: str, opener=urllib.request.urlopen) -> str:
    """The spans to the collector, as OTLP over HTTP (JSON). What happened,
    in words, for the log; never raises."""
    if not endpoint or not spans:
        return "no trace store set" if not endpoint else "nothing to send"
    body = {"resourceSpans": [{"resource": {"attributes": _attributes({"service.name": service})},
                               "scopeSpans": [{"scope": {"name": "agents"}, "spans": spans}]}]}
    request = urllib.request.Request(f"{endpoint.rstrip('/')}/v1/traces", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            status = getattr(response, "status", 200)
        return f"sent {len(spans)} span(s)" if 200 <= status < 300 else f"the trace store answered HTTP {status}"
    except urllib.error.HTTPError as error:
        error.close()
        return f"the trace store answered HTTP {error.code}"
    except (urllib.error.URLError, OSError, ValueError) as error:
        return f"the trace store could not be reached ({type(error).__name__})"
