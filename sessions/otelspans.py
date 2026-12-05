"""Session events as OpenTelemetry spans in the lab's trace store (the related change;
docs/sessions.md, "One log, two views").

The store's log is the owner's plain timeline; this sends the same log to
the trace store's collector (infrastructure helm/traces), so an engineer reads it
as a trace tree beside the model calls: one log, two views.

The shape is OpenTelemetry's for agents (the GenAI conventions):

- one trace per session (`session_trace_id`: the tenant and the session),
  its root span `session.opened`;
- one span per event, under the root, named by the event's type, with
  `gen_ai.conversation.id` = the session;
- an attempt is `invoke_agent <ghost>` from its start to its finish
  (`gen_ai.operation.name` invoke_agent, `gen_ai.agent.name`), and a review
  is `execute_tool review` (`gen_ai.tool.name`);
- an attempt that names its work run links to that run's own trace, where
  its model calls are (`run.trace_id`: agents agentlib/traces.py
  `run_trace_id`, the same words).

**No content.** A span carries the event's type, sequence, class, time and
who did it (a ghost by its name, a person only as "person"), and a few
fields from a fixed list (an outcome, a verdict, a round, a model, a pull
request's number). Never a summary, a note, a message, a title, a diff or
a link: the collector strips prompts and credentials again, and nothing
here gives it any.

The exporter reads the log after commit, through the change cursor
(`Store.live_page`), from where each tenant's log stood when the store
started; it sends at most a page a tenant a pass, and an export that fails
is a line in the log, never a held append. Off unless the configuration
names the collector (`traces.endpoint`). Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

__all__ = ["Exporter", "spans_of", "session_trace_id", "run_trace_id", "PASS_SECONDS"]

PASS_SECONDS = 5
PAGE = 500
TIMEOUT = 5
# The payload fields a span may carry: short words and numbers, never text people wrote.
KEPT = {"outcome": str, "verdict": str, "risk": str, "round": int, "model": str, "mode": str, "number": int, "pr": int, "turns": int,
        "duration_seconds": int, "workflow": str, "kind": str, "assigned_by": str, "roster": str}
# A kept field's word: short, and never shaped like a credential.
_SHORT = re.compile(r"[A-Za-z0-9._:/-]{1,40}")
_SECRETISH = re.compile(r"(ghp_|gho_|ghs_|ghu_|github_pat_|sk-|xox[abpr]-|AKIA|ASIA|eyJhbGci)", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z0-9._:#/@-]{1,80}")


def _hex(*parts, size: int) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:size]


def session_trace_id(tenant: str, session_id: str) -> str:
    return _hex("session", tenant, session_id, size=32)


def _root_span_id(tenant: str, session_id: str) -> str:
    return _hex("session-root", tenant, session_id, size=16)


def run_trace_id(tenant: str, run_id) -> str:
    """A work run's own trace (agents agentlib/traces.py `run_trace_id`)."""
    slug = "".join(c if c.isalnum() and c.isascii() else "-" for c in str(tenant).lower()).strip("-")
    return hashlib.sha256(f"run|{slug}|{int(run_id)}".encode()).hexdigest()[:32]


def _ns(value) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp() * 1e9)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1e9)
    except ValueError:
        return int(time.time() * 1e9)


def _value(value) -> dict:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_value(v) for v in value]}}
    return {"stringValue": str(value)}


def _attributes(attrs: dict) -> list:
    return [{"key": k, "value": _value(v)} for k, v in attrs.items() if v is not None and v != ""]


def _who(actor) -> dict:
    """Who did it: a ghost or the system by name, a person only as a person."""
    actor = actor if isinstance(actor, dict) else {}
    kind = str(actor.get("kind") or "")[:20]
    out = {"session.actor.kind": kind if _WORD.fullmatch(kind or "-") else ""}
    name = actor.get("id")
    if kind in ("ghost", "system", "vector", "lead") and isinstance(name, str) and _WORD.fullmatch(name):
        out["gen_ai.agent.name" if kind == "ghost" else "session.actor.id"] = name
    return out


def _kept(payload) -> dict:
    out = {}
    for key, kind in KEPT.items():
        value = (payload or {}).get(key) if isinstance(payload, dict) else None
        if kind is int and isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 12:
            out[f"session.{key}"] = value
        elif kind is str and isinstance(value, str) and _SHORT.fullmatch(value) and not _SECRETISH.search(value):
            out[f"session.{key}"] = value
    return out


def spans_of(tenant: str, event: dict, started: dict) -> list:
    """The spans for one event (OTLP JSON). `started`: attempt id -> when its
    attempt.started happened (ns), kept across calls for the attempt's span."""
    session, kind = event["session_id"], event["type"]
    trace, root = session_trace_id(tenant, session), _root_span_id(tenant, session)
    at = _ns(event.get("occurred_at"))
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    base = {"gen_ai.conversation.id": session, "session.event.type": kind, "session.event.seq": int(event.get("seq") or 0),
            "session.event.class": event.get("class") or "", "langfuse.session.id": session,
            "langfuse.trace.tags": [f"company:{tenant}", "workflow:session"], "langfuse.trace.metadata.company": tenant,
            "langfuse.trace.metadata.workflow": "session", **_who(event.get("actor")), **_kept(payload)}
    if event.get("attempt_id"):
        base["session.attempt"] = str(event["attempt_id"])[:80]
    run = payload.get("run_id")
    if isinstance(run, int) and not isinstance(run, bool) and run > 0:
        base["run.trace_id"] = run_trace_id(tenant, run)

    def span(span_id: str, parent: str, name: str, start: int, end: int, attrs: dict, ok: bool = True) -> dict:
        out = {"traceId": trace, "spanId": span_id, "name": name[:120], "kind": 1, "startTimeUnixNano": str(start),
               "endTimeUnixNano": str(max(start, end)), "attributes": _attributes(attrs), "status": {"code": 1 if ok else 2}}
        if parent:
            out["parentSpanId"] = parent
        return out

    if kind == "session.opened":
        return [span(root, "", "session", at, at, {**base, "langfuse.trace.name": "session"})]
    spans = [span(_hex("event", tenant, event.get("event_id") or f"{session}/{event.get('seq')}", size=16), root, kind, at, at, base)]
    attempt = base.get("session.attempt") or (str(payload.get("number")) if isinstance(payload.get("number"), int) else "")
    if kind == "attempt.started" and attempt:
        started[(tenant, session, attempt)] = at
    elif kind in ("attempt.finished", "attempt.cancelled") and attempt:
        begun = started.pop((tenant, session, attempt), None)
        duration = payload.get("duration_seconds")
        if begun is None and isinstance(duration, int) and not isinstance(duration, bool) and duration >= 0:
            begun = at - duration * 10 ** 9
        ghost = base.get("gen_ai.agent.name") or "ghost"
        spans.append(span(_hex("attempt", tenant, session, attempt, size=16), root, f"invoke_agent {ghost}", begun or at, at,
                          {**base, "gen_ai.operation.name": "invoke_agent"},
                          ok=kind == "attempt.finished" and payload.get("outcome") not in ("failure", "failed", "error")))
    elif kind == "review.verdict":
        spans[0]["name"] = "execute_tool review"
        spans[0]["attributes"] += _attributes({"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "review"})
    if len(started) > 10000:
        for key in list(started)[:5000]:
            started.pop(key, None)
    return spans


class Exporter:
    """The store's log to the trace store's collector, after commit, tenant
    by tenant. `store`: the Store (its `live_head` and `live_page`)."""

    def __init__(self, store, tenants: dict, endpoint: str, log=print, opener=urllib.request.urlopen):
        self.store, self.tenants, self.endpoint, self.log, self.opener = store, tenants, endpoint.rstrip("/"), log, opener
        self.after: dict = {}
        self.started: dict = {}
        self.stop = threading.Event()

    def start_cursors(self) -> None:
        for slug, tenant in self.tenants.items():
            try:
                self.after[slug] = self.store.live_head(tenant)
            except Exception as error:  # noqa: BLE001 - a measurement, never the store's failure
                self.log(event="traces", result="failed", reason=f"cursor: {type(error).__name__}", tenant=slug)

    def send(self, spans: list) -> bool:
        body = {"resourceSpans": [{"resource": {"attributes": _attributes({"service.name": "session-store"})},
                                   "scopeSpans": [{"scope": {"name": "sessions"}, "spans": spans}]}]}
        request = urllib.request.Request(f"{self.endpoint}/v1/traces", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=TIMEOUT) as response:
                return 200 <= getattr(response, "status", 200) < 300
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def pass_once(self) -> int:
        """One page of each tenant's new events; how many spans went."""
        sent = 0
        for slug, tenant in self.tenants.items():
            if slug not in self.after:
                continue
            try:
                events, cursor = self.store.live_page(tenant, self.after[slug], limit=PAGE)
            except Exception as error:  # noqa: BLE001
                self.log(event="traces", result="failed", reason=f"read: {type(error).__name__}", tenant=slug)
                continue
            spans = [s for e in events for s in spans_of(slug, e, self.started)]
            if spans and not self.send(spans):
                # Tried once; the log goes on (measurement never holds the store).
                self.log(event="traces", result="failed", reason="the collector did not take them", tenant=slug, spans=len(spans))
            sent += len(spans)
            self.after[slug] = cursor
        return sent

    def run(self) -> None:
        self.start_cursors()
        while not self.stop.wait(PASS_SECONDS):
            self.pass_once()
