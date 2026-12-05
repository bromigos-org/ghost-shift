"""What a run spent, to the lab's trace store (EXAMPLE-638, EXAMPLE-640;
agentlib/traces.py): one root span per attempt with the run's tags on every
span, the model's token totals as a generation under it, OTLP over HTTP
(JSON) to the collector, never a prompt, and a failed export never stops a
run.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
import unittest.mock
import urllib.error

import fake_github as fx

from agentlib import config, traces

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))


class Opener:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.sent = status, error, []

    def __call__(self, request, timeout=None):
        self.sent.append((request.full_url, request.headers, json.loads(request.data)))
        if self.error is not None:
            raise self.error
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def attrs(span) -> dict:
    out = {}
    for a in span["attributes"]:
        v = a["value"]
        out[a["key"]] = v.get("stringValue", v.get("intValue", v.get("arrayValue")))
    return out


class Tags(unittest.TestCase):
    def test_every_span_of_a_run_carries_its_facts(self):
        t = traces.tags(company="Bromigos", project="app", workflow="work", ticket="app#7", attempt=2, family="claude", plan="claude-max",
                        model="claude-opus-5.5")
        self.assertEqual(t["langfuse.trace.metadata.ticket"], "app#7")
        self.assertEqual(t["langfuse.session.id"], "app#7", "a ticket's attempts are one session")
        self.assertEqual(t["langfuse.trace.tags"], ["company:bromigos", "project:app", "workflow:work", "family:claude", "plan:claude-max"],
                         "the business as the broker names it")
        self.assertEqual(t["langfuse.trace.metadata.model"], "claude-opus-5.5")
        self.assertNotIn("gen_ai.request.model", t, "a root span with it would count as a generation")
        self.assertNotIn("langfuse.trace.metadata.ghost", t, "an empty fact is left out")
        with self.assertRaises(ValueError):
            traces.tags(prompt="anything")

    def test_what_paid(self):
        self.assertEqual(traces.plan_of("lab"), "lab")
        self.assertEqual(traces.plan_of("gpt", "gpt-6.2-sol"), "chatgpt")
        self.assertEqual(traces.plan_of("gpt", "copilot-gpt-6.2-sol"), "copilot")
        self.assertEqual(traces.plan_of("claude"), "claude-max")

    def test_token_totals_as_a_generation(self):
        used = traces.usage_attrs("claude-opus-5.5", {"input": 1200, "output": 300, "cache_read": 40000})
        self.assertEqual((used["langfuse.observation.type"], used["gen_ai.usage.input_tokens"], used["gen_ai.usage.cache_read_input_tokens"]),
                         ("generation", 1200, 40000))
        self.assertEqual(traces.usage_attrs("m", None), {})


class ClaudesCounts(unittest.TestCase):
    """Langfuse takes an input count to hold the cache and takes it back out;
    Claude's own count leaves it out. Checked against Langfuse 4.80.0: a
    Claude run's totals as they were stored an input of 0."""

    def test_claudes_input_gets_the_cache_back(self):
        used = traces.usage_attrs("claude-sonnet-4-5", {"input": 1000, "output": 200, "cache_read": 5000, "cache_write": 300}, cache_apart=True)
        self.assertEqual((used["gen_ai.usage.input_tokens"], used["gen_ai.usage.cache_read_input_tokens"], used["gen_ai.usage.cache_creation_input_tokens"]),
                         (6300, 5000, 300))
        gateway = traces.usage_attrs("gpt-6.2-sol", {"input": 900, "output": 80, "cached": 600})
        self.assertEqual(gateway["gen_ai.usage.input_tokens"], 900, "the gateway's count already holds the cache")

    def test_a_schedule_on_claude_code_says_so_by_its_keys(self):
        import schedule as schedule_steps
        from agentlib import schedules
        cfg = config.parse(fx.BUSINESS + "traces:\n  endpoint: http://c:4318\n")
        job = schedules.parse("retro", "---\nname: Retro\nwhen: daily 09:00\ntools: [github-read]\nkind: retro\n---\n" + "Count the week. " * 10)
        result = {"ok": True, "model": "claude-opus-5.5", "tokens": {"input_tokens": 70, "output_tokens": 9, "cache_read_input_tokens": 500}}
        sent = []
        with unittest.mock.patch.object(traces, "export", lambda endpoint, spans, service, opener=None: sent.append(spans) or "sent"), \
             contextlib.redirect_stdout(io.StringIO()):
            schedule_steps.send_schedule_trace(cfg, job, result, False, 1)
        self.assertEqual(attrs(sent[0][1])["gen_ai.usage.input_tokens"], "570")


class ClaudeCodesOwnCalls(unittest.TestCase):
    """A run on Claude Code: its calls send their own spans under the run's
    root span, with the run's tags as resource attributes (infrastructure
    helm/traces `transform/run` sets them on every span), and the run's
    totals stay on a plain span."""

    def setUp(self):
        self.trace = traces.Trace("work app#7 attempt 2", traces.tags(company="Bromigos", project="app", workflow="work", ticket="app#7", attempt=2,
                                                                       family="claude", plan="claude-max", model="claude-opus-5.5"))

    def test_the_environment_turns_on_traces_alone_under_the_run(self):
        env = traces.call_env(self.trace, "http://c:4318/")
        self.assertEqual((env["CLAUDE_CODE_ENABLE_TELEMETRY"], env["CLAUDE_CODE_ENHANCED_TELEMETRY_BETA"], env["OTEL_TRACES_EXPORTER"]), ("1", "1", "otlp"))
        self.assertEqual((env["OTEL_METRICS_EXPORTER"], env["OTEL_LOGS_EXPORTER"]), ("none", "none"))
        self.assertEqual(env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"], "http://c:4318/v1/traces")
        self.assertEqual(env["TRACEPARENT"], f"00-{self.trace.trace_id}-{self.trace.span_id}-01")
        for never in ("OTEL_LOG_USER_PROMPTS", "OTEL_LOG_TOOL_DETAILS", "OTEL_LOG_TOOL_CONTENT", "OTEL_LOG_ASSISTANT_RESPONSES", "ENABLE_BETA_TRACING_DETAILED"):
            self.assertNotIn(never, env)

    def test_the_tags_go_as_resource_attributes_the_collector_reads(self):
        resource = dict(pair.split("=", 1) for pair in traces.call_env(self.trace, "http://c:4318")["OTEL_RESOURCE_ATTRIBUTES"].split(","))
        self.assertEqual(resource["run.tags"], "company:bromigos|project:app|workflow:work|family:claude|plan:claude-max")
        self.assertEqual((resource["run.company"], resource["run.ticket"], resource["run.attempt"], resource["run.plan"]), ("bromigos", "app#7", "2", "claude-max"))
        self.assertNotIn("run.model", resource, "the model is each call's own")
        for value in resource.values():
            self.assertNotRegex(value, r"[\s,;\"\\]", "OTEL_RESOURCE_ATTRIBUTES refuses these")

    def test_the_totals_are_never_counted_again(self):
        totals = traces.totals_attrs({"input": 1000, "output": 200, "cache_read": 5000})
        self.assertEqual(totals, {"run.tokens.input": 1000, "run.tokens.output": 200, "run.tokens.cache_read": 5000})
        self.assertFalse(any(k.startswith("gen_ai.") or k == "langfuse.observation.type" for k in totals), "not a generation")

    def test_the_work_run_uses_them_on_claude_code_only(self):
        import inspect
        import work
        source = inspect.getsource(work.run)
        self.assertIn('traces_mod.call_env(trace, cfg.traces_endpoint) if trace is not None and harness == "claude" else {}', source)
        self.assertIn("traces_mod.totals_attrs(report[\"tokens\"])", source)


class Families(unittest.TestCase):
    def test_a_models_family_and_the_gateways_words_for_tokens(self):
        self.assertEqual(traces.family_of("gpt-6.2-sol"), "gpt")
        self.assertEqual(traces.family_of("copilot-gemini-4-neon"), "gemini")
        self.assertEqual(traces.family_of("hive"), "lab")
        self.assertEqual(traces.family_of("odd", {"odd": "lab"}), "lab", "business.yml's word first")
        used = traces.usage_attrs("gpt-6.2-sol", {"input": 900, "output": 80, "cached": 600, "reasoning": 40})
        self.assertEqual((used["gen_ai.usage.cache_read_input_tokens"], used["gen_ai.usage.reasoning_tokens"]), (600, 40))
        raw = traces.usage_attrs("claude", {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 5})
        self.assertEqual((raw["gen_ai.usage.input_tokens"], raw["gen_ai.usage.cache_read_input_tokens"]), (10, 5))


class GateAndSchedules(unittest.TestCase):
    def sent(self, call):
        sent = []
        with unittest.mock.patch.object(traces, "export", lambda endpoint, spans, service, opener=None: sent.append((endpoint, spans, service)) or "sent"):
            with contextlib.redirect_stdout(io.StringIO()):
                call()
        return sent

    def test_the_gates_review_is_a_root_span_with_its_tokens(self):
        import review
        cfg = config.parse(fx.BUSINESS + "traces:\n  endpoint: http://c:4318\n")
        with unittest.mock.patch.object(review, "LAST_MODEL", "gpt-6.2-sol"), unittest.mock.patch.dict(review.LAST_TOKENS, {"input": 5000, "output": 300}, clear=True):
            (endpoint, (root, child), service), = self.sent(lambda: review.send_gate_trace(cfg, {"repo": "app", "pr": 12, "sha": "a" * 40}, {"issue": 7}, "ok", 1))
        self.assertEqual((endpoint, service, root["name"]), ("http://c:4318", "agents-review", "review app#12 aaaaaaaaaaaa"))
        a = attrs(child)
        self.assertEqual((a["langfuse.trace.metadata.workflow"], a["langfuse.trace.metadata.ticket"], a["gen_ai.usage.input_tokens"]), ("review", "app#7", "5000"))
        self.assertEqual(a["langfuse.trace.metadata.plan"], "chatgpt")
        self.assertEqual(self.sent(lambda: review.send_gate_trace(fx.cfg(), {"repo": "app", "pr": 1, "sha": "b" * 40}, {}, "ok", 1)), [], "off without an endpoint")

    def test_a_scheduled_run_is_a_root_span_and_a_skip_sends_nothing(self):
        import schedule as schedule_steps
        from agentlib import schedules
        cfg = config.parse(fx.BUSINESS + "traces:\n  endpoint: http://c:4318\n")
        job = schedules.parse("retro", "---\nname: Retro\nwhen: daily 09:00\ntools: [github-read]\nkind: retro\n---\n" + "Count the week. " * 10)
        result = {"ok": True, "model": "claude-opus-5.5", "turns": 4, "tokens": {"input_tokens": 70, "output_tokens": 9}}
        (_e, (root, child), service), = self.sent(lambda: schedule_steps.send_schedule_trace(cfg, job, result, False, 1))
        self.assertEqual((root["name"], service), ("schedule retro", "agents-schedule"))
        self.assertEqual(attrs(child)["langfuse.trace.metadata.schedule"], "retro")
        self.assertEqual(self.sent(lambda: schedule_steps.send_schedule_trace(cfg, job, {"ok": True, "skipped": True}, False, 1)), [])


class Spans(unittest.TestCase):
    def test_a_root_span_with_its_generation_in_otlp_json(self):
        clock = iter([1_000, 5_000]).__next__
        trace = traces.Trace("work app#7 attempt 1", traces.tags(company="Acme", ticket="app#7"), now=clock)
        trace.child("model usage", traces.usage_attrs("m", {"input": 5}), 1_000, 4_000)
        root, child = trace.finish("success", turns="12")
        self.assertEqual((root["traceId"], child["traceId"]), (trace.trace_id, trace.trace_id))
        self.assertEqual(child["parentSpanId"], root["spanId"])
        self.assertNotIn("parentSpanId", root)
        self.assertEqual((root["startTimeUnixNano"], root["endTimeUnixNano"]), ("1000", "5000"))
        self.assertEqual(attrs(root)["run.outcome"], "success")
        self.assertEqual(attrs(child)["langfuse.trace.metadata.ticket"], "app#7", "the tags on every span")
        self.assertRegex(trace.traceparent, r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
        self.assertFalse(any("prompt" in a["key"] or "input.value" in a["key"] for s in (root, child) for a in s["attributes"]))

    def test_export_is_otlp_over_http_and_never_raises(self):
        trace = traces.Trace("x", {})
        opener = Opener()
        self.assertEqual(traces.export("http://traces-collector.traces.svc.cluster.local:4318", trace.finish("success"), "agents-work", opener),
                         "sent 1 span(s)")
        url, headers, body = opener.sent[0]
        self.assertEqual(url, "http://traces-collector.traces.svc.cluster.local:4318/v1/traces")
        self.assertEqual(headers["Content-type"], "application/json")
        self.assertEqual(body["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["name"], "x")
        down = Opener(error=urllib.error.URLError("refused"))
        self.assertIn("could not be reached", traces.export("http://c:4318", trace.finish("x"), "s", down))
        refused = Opener(error=urllib.error.HTTPError("u", 503, "no", {}, io.BytesIO()))
        self.assertIn("HTTP 503", traces.export("http://c:4318", trace.finish("x"), "s", refused))
        self.assertEqual(traces.export("", trace.finish("x"), "s", opener), "no trace store set")


class TheSetting(unittest.TestCase):
    def test_off_unless_business_yml_names_the_collector(self):
        self.assertEqual(fx.cfg().traces_endpoint, "")
        on = config.parse(fx.BUSINESS + "traces:\n  endpoint: http://traces-collector.traces.svc.cluster.local:4318/\n")
        self.assertEqual(on.traces_endpoint, "http://traces-collector.traces.svc.cluster.local:4318")
        for wrong in ("traces:\n  endpoint: ftp://x\n", "traces:\n  endpoint: http://x:4318\n  key: y\n"):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + wrong)


if __name__ == "__main__":
    unittest.main()
