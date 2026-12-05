"""The session log as OpenTelemetry spans in the lab's trace store (EXAMPLE-986;
sessions/otelspans.py; docs/sessions.md, "One log, two views"): one trace
per session in the GenAI agent shape, an attempt as invoke_agent, a review
as execute_tool, a link to the work run's own trace, never content; and
the exporter, after commit, from the change cursor, never holding an
append.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import otelspans  # noqa: E402
import sessions as S  # noqa: E402
from test_sessions import DSN, REQUIRE_DB, DatabaseCase, fleet_event  # noqa: E402

SESSION = "ses_0123456789abcdefghjkmnpqrs"


def attrs(span) -> dict:
    out = {}
    for a in span["attributes"]:
        value = a["value"]
        out[a["key"]] = value.get("stringValue", value.get("intValue", value.get("boolValue",
                                                                                  [v.get("stringValue") for v in value.get("arrayValue", {}).get("values", [])])))
    return out


def event(type_, seq, at, payload=None, actor=None, attempt=None, **more):
    return {"event_id": f"evt_{seq:026d}"[:30], "session_id": SESSION, "seq": seq, "tenant_seq": seq, "type": type_, "occurred_at": at,
            "actor": actor or {"kind": "planner", "id": "tick"}, "attempt_id": attempt, "class": "work", "payload": payload or {}, **more}


class Shape(unittest.TestCase):
    def test_one_trace_per_session_its_root_and_a_span_per_event(self):
        started = {}
        (root,) = otelspans.spans_of("bromigos", event("session.opened", 1, "2026-12-02T10:00:00Z"), started)
        (step,) = otelspans.spans_of("bromigos", event("pr.opened", 2, "2026-12-02T10:05:00Z", {"pr": 12, "repo": "app"}), started)
        self.assertEqual(root["traceId"], otelspans.session_trace_id("bromigos", SESSION))
        self.assertEqual(step["traceId"], root["traceId"])
        self.assertNotIn("parentSpanId", root)
        self.assertEqual(step["parentSpanId"], root["spanId"])
        a = attrs(step)
        self.assertEqual((step["name"], a["gen_ai.conversation.id"], a["session.event.type"], a["session.pr"]), ("pr.opened", SESSION, "pr.opened", "12"))
        self.assertEqual(a["langfuse.trace.tags"], ["company:bromigos", "workflow:session"])
        self.assertNotIn("gen_ai.request.model", a, "a session event is never counted as a model call")
        self.assertNotEqual(otelspans.session_trace_id("bromigos", SESSION), otelspans.session_trace_id("exampleco", SESSION))

    def test_an_attempt_is_invoke_agent_from_start_to_finish_linked_to_its_run(self):
        started = {}
        ghost = {"kind": "ghost", "id": "koschei"}
        otelspans.spans_of("bromigos", event("attempt.started", 3, "2026-12-02T10:00:00Z", {"run_id": 555, "mode": "new"}, ghost, "att_1"), started)
        spans = otelspans.spans_of("bromigos", event("attempt.finished", 4, "2026-12-02T10:20:00Z", {"outcome": "success", "turns": 31}, ghost, "att_1"),
                                   started)
        agent = next(s for s in spans if s["name"] == "invoke_agent koschei")
        a = attrs(agent)
        self.assertEqual((a["gen_ai.operation.name"], a["gen_ai.agent.name"], a["session.turns"]), ("invoke_agent", "koschei", "31"))
        self.assertEqual(int(agent["endTimeUnixNano"]) - int(agent["startTimeUnixNano"]), 20 * 60 * 10 ** 9)
        self.assertEqual(agent["status"]["code"], 1)
        start_span = otelspans.spans_of("bromigos", event("attempt.started", 5, "2026-12-02T11:00:00Z", {"run_id": 555}, ghost, "att_2"), {})[0]
        self.assertEqual(attrs(start_span)["run.trace_id"], otelspans.run_trace_id("bromigos", 555))
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import traces
        self.assertEqual(otelspans.run_trace_id("bromigos", 555), traces.run_trace_id("Bromigos", 555), "the work run's own trace")
        # A finish whose start this exporter never saw: its duration says when it began.
        (_, late) = otelspans.spans_of("bromigos", event("attempt.finished", 6, "2026-12-02T12:00:00Z", {"outcome": "failure", "duration_seconds": 60},
                                                         ghost, "att_3"), {})
        self.assertEqual(int(late["endTimeUnixNano"]) - int(late["startTimeUnixNano"]), 60 * 10 ** 9)
        self.assertEqual(late["status"]["code"], 2)

    def test_a_review_is_execute_tool(self):
        (span,) = otelspans.spans_of("bromigos", event("review.verdict", 7, "2026-12-02T10:30:00Z", {"verdict": "approve", "round": 2,
                                                                                                    "model": "gpt-6.2-sol"}), {})
        a = attrs(span)
        self.assertEqual((span["name"], a["gen_ai.operation.name"], a["gen_ai.tool.name"], a["session.verdict"], a["session.round"]),
                         ("execute_tool review", "execute_tool", "review", "approve", "2"))

    def test_never_content_and_never_a_person_s_id(self):
        secret = "sk-ant-api03-" + "Q" * 40
        payload = {"summary": "Fixed the parser for jane@example.com", "note": "a person's words", "title": "Fix the parser", "url": "https://x/y",
                   "diff_summary": {"files": [{"path": "src/secret.py"}]}, "outcome": secret, "verdict": "approve"}
        spans = otelspans.spans_of("bromigos", event("review.verdict", 8, "2026-12-02T10:30:00Z", payload, {"kind": "person", "id": "uid-owner-0001"}), {})
        text = json.dumps(spans)
        for never in ("Fixed the parser", "jane@example.com", "a person's words", "https://x/y", "src/secret.py", secret, "uid-owner-0001"):
            self.assertNotIn(never, text)
        self.assertEqual(attrs(spans[0])["session.actor.kind"], "person")

    def test_the_setting(self):
        base = {"tenants": {"bromigos": {}}, "writers": {}}
        self.assertEqual(S.parse_config(json.dumps(base)).traces_endpoint, "")
        on = S.parse_config(json.dumps({**base, "traces": {"endpoint": "http://traces-collector.traces.svc.cluster.local:4318"}}))
        self.assertEqual(on.traces_endpoint, "http://traces-collector.traces.svc.cluster.local:4318")
        for bad in ({"endpoint": "ftp://x"}, {"endpoint": "http://x:4318/v1/traces"}, {"endpoint": "http://x", "key": "y"}):
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps({**base, "traces": bad}))


class Collector:
    """A stand-in collector: takes OTLP JSON, or refuses while `down`."""

    def __init__(self):
        self.bodies, self.down = [], False

    def __call__(self, request, timeout=None):
        if self.down:
            raise OSError("refused")
        self.bodies.append((request.full_url, json.loads(request.data)))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    status = 200

    def spans(self):
        return [s for _url, body in self.bodies for r in body["resourceSpans"] for sc in r["scopeSpans"] for s in sc["spans"]]


@unittest.skipUnless(DSN or REQUIRE_DB, "needs Postgres: SESSIONS_TEST_DSN")
class FromTheLog(DatabaseCase):
    def test_after_commit_from_where_the_log_stood_and_never_holding_an_append(self):
        self.assertEqual(self.post([fleet_event(key="9001/1")])[0], 200, "before the exporter starts: not sent")
        collector, logs = Collector(), []
        exporter = otelspans.Exporter(self.store, self.config.tenants, "http://traces-collector:4318", log=lambda **f: logs.append(f), opener=collector)
        exporter.start_cursors()
        self.assertEqual(exporter.pass_once(), 0)
        status, _ = self.post([fleet_event(key="9001/2", anchor="github:42#8"),
                               fleet_event(type_="attempt.finished", key="9001/3", anchor="github:42#8", payload={"repo": "app", "issue": 8, "outcome": "success",
                                                                                                                 "duration_seconds": 90, "run_id": 556})])
        self.assertEqual(status, 200)
        self.assertGreaterEqual(exporter.pass_once(), 3)
        url, _body = collector.bodies[-1]
        self.assertEqual(url, "http://traces-collector:4318/v1/traces")
        names = [s["name"] for s in collector.spans()]
        self.assertIn("session", names, "the new session's root")
        self.assertIn("attempt.finished", names)
        self.assertNotIn("Fix the parser on empty input", json.dumps(collector.bodies), "never the session's title")
        self.assertEqual(exporter.pass_once(), 0, "each event once")
        collector.down = True
        self.assertEqual(self.post([fleet_event(key="9001/4", anchor="github:42#9")])[0], 200)
        exporter.pass_once()
        self.assertTrue(any(line.get("event") == "traces" and line.get("result") == "failed" for line in logs), logs)
        self.assertEqual(self.post([fleet_event(key="9001/5", anchor="github:42#10")])[0], 200, "a collector down never holds an append")


if __name__ == "__main__":
    unittest.main()
