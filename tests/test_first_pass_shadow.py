"""The lab's reject-only first pass without and with a passing pilot report, through the production
path (ticket 1772, re-filed from control#1702 / ticket 1550).

scripts/first_pass_replay.py measures what the lab's model says about real
changes, but it calls `ask_first_pass` alone: it skips the router
(`gate_review`, `gate_models`) and the verdict handler (`report`, the
Reviews ledger). This module runs the review's own jobs instead:
`review.gate()` (the gate's job: first pass, pre-filter, the gate models of
another family than the writer, in order) and then `review.report()` (the
verdict parser and the ledger line the planner trusts). They run against a
stand-in gateway and a fake GitHub, with this business's own review routing
from business.yml (`fake_github.own_business()`: the first pass, the
pre-filter, the gate model, its fallbacks and the model families).

Without a passing pilot report it is not asked, and the gate is asked what it
is asked with no first pass set.
With one, a broken change and a test-weakening change are sent back without
a paid review, that a clean change goes
on to a reviewer of another family, and that the first pass (the local
pass) cannot approve anything. The lab's model is also this business's last
gate fallback (business.yml, 2026-12-09). That is a separate role on
another route, and one test pins down that an approval from it comes only
after every paid gate was tried and refused.

The stand-in's answers are canned, so this checks the path and not the lab
model's judgement; the replay (data/first-pass-replay-2026-12-06.json) did
that. No network.
"""

from __future__ import annotations

import dataclasses
import json
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from uuid import uuid4

import fake_github as fx
from fake_github import ACTIONS_BOT, SHA, own_business

import review
import review_chain
from agentlib import firstpasspilot, markers, responses, verdict
from test_first_pass_pilot import passing_report
from test_review_and_schedule import Base, finished, stream

# This business's review routing, read once (Base patches config.load).
PRODUCTION = own_business()
# The public tree and tests/make_copy.py both omit this business's own tests.
CONTROL_CHECKOUT = Path(__file__).with_name("test_this_business.py").is_file() and not fx.taken_copy()

# The stand-in for the lab's model gateway (LiteLLM, business.yml
# `review.gateway_url`). It refuses what the real one refuses, for every
# field the review path sends. The sources, by field:
# - the routes and their bodies: OpenAI's API reference, which LiteLLM's
#   proxy serves. Chat Completions, POST /v1/chat/completions:
#   https://platform.openai.com/docs/api-reference/chat/create (`model` and
#   `messages` required; `response_format` of type text, json_object or
#   json_schema, and json_schema needs a `name` of at most 64 of [A-Za-z0-9_-]
#   and a `schema`; optional `json_schema.description` is a string and
#   `max_completion_tokens` is an integer). Responses, POST /v1/responses:
#   https://platform.openai.com/docs/api-reference/responses/create (`model`
#   required; `input` as text or a list of messages whose content parts are
#   `input_text`; structured output is `text.format`, with `name` and
#   `schema` on the format itself, and that route has no `response_format`).
#   API version v1. The documentation endpoints could not be reached in
#   the 2026-12-14 run, so these shapes rely on the inherited references.
# - `no-log` and `disable_fallbacks`: LiteLLM's own request-body flags
#   (https://docs.litellm.ai/docs/proxy/logging, "no-log";
#   https://docs.litellm.ai/docs/proxy/reliability, "disable_fallbacks").
#   Any other top-level field the reference does not name is refused, as
#   OpenAI refuses it ("Unrecognized request argument supplied").
# - an unknown model: LiteLLM's answer as recorded in
#   tests/test_review_and_schedule.py (HTTP 400, "Invalid model name passed
#   in model=...", type invalid_request_error, param model).
# - a missing or incorrect key: LiteLLM's virtual-key authentication requires
#   an issued key (https://docs.litellm.ai/docs/proxy/virtual_keys).
# - the route as served: what docs/media.md recorded on 2026-11-30 (the
#   gate's model through LiteLLM's `/v1/responses`), and the measurement in
#   docs/how-it-works.md (2026-12-01: `text.format` with the verdict's schema
#   reaches the lab's vLLM through the gateway). LiteLLM serves every model of
#   its list on both routes.
CHAT_KEYS = {"model", "messages", "temperature", "max_tokens", "max_completion_tokens", "stream", "response_format", "top_p", "stop",
             "seed", "n", "user", "metadata", "no-log", "disable_fallbacks"}
# `litellm_session_id`: LiteLLM's own, which the lab's gateway took on 2026-12-16 (agentlib/responses.py `request_parts`).
# `prompt_cache_key`: a string, in OpenAI's Responses reference (POST /v1/responses, API v1); LiteLLM 1.115.0 lists it among
# the Responses request's own parameters (litellm/types/llms/openai.py `ResponsesAPIOptionalRequestParams`, read 2026-12-23),
# and the OpenAI SDK generated from the API's spec types it `prompt_cache_key: Optional[str]` (openai 3.76.1,
# openai/types/responses/response_create_params.py, read 2026-12-23). The stand-in takes only a non-empty string.
RESPONSES_KEYS = {"litellm_session_id", "prompt_cache_key", "model", "input", "instructions", "stream", "store", "text", "temperature", "max_output_tokens", "top_p",
                  "reasoning", "metadata", "user", "no-log", "disable_fallbacks"}
ROLES = {"system", "developer", "user", "assistant"}
SCHEMA_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
SCHEMA_KEYS = {"name", "schema", "strict", "description"}


def _format_error(fmt) -> str:
    if not isinstance(fmt, dict) or fmt.get("type") not in ("text", "json_object", "json_schema"):
        return "format.type must be text, json_object or json_schema"
    if fmt["type"] != "json_schema":
        return ""
    return _schema_error({name: value for name, value in fmt.items() if name != "type"})


def _schema_error(fmt: dict) -> str:
    if set(fmt) - SCHEMA_KEYS:
        return f"unknown schema fields {sorted(set(fmt) - SCHEMA_KEYS)}"
    if not isinstance(fmt.get("name"), str) or not SCHEMA_NAME.fullmatch(fmt["name"]):
        return "json_schema needs a name of at most 64 letters, digits, _ or -"
    if not isinstance(fmt.get("schema"), dict) or not isinstance(fmt["schema"].get("type"), str):
        return "json_schema needs a schema object with a type"
    if "strict" in fmt and not isinstance(fmt["strict"], bool):
        return "strict must be a boolean"
    if "description" in fmt and not isinstance(fmt["description"], str):
        return "description must be a string"
    return ""


def _number_error(body: dict, name: str, low: float, high: float | None = None, whole=False) -> str:
    if name not in body:
        return ""
    value = body[name]
    if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)) or value < low or (high is not None and value > high):
        return f"{name} out of range"
    return ""


def chat_error(body: dict) -> str:
    unknown = set(body) - CHAT_KEYS
    if unknown:
        return f"Unrecognized request argument supplied: {', '.join(sorted(unknown))}"
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return "messages is required and must be a non-empty array"
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ROLES or not isinstance(message.get("content"), str) or not message["content"]:
            return "each message needs a known role and text content"
    for name in ("stream", "no-log", "disable_fallbacks"):
        if name in body and not isinstance(body[name], bool):
            return f"{name} must be a boolean"
    error = (_number_error(body, "temperature", 0, 2) or _number_error(body, "max_tokens", 1, whole=True)
             or _number_error(body, "max_completion_tokens", 1, whole=True)
             or _number_error(body, "top_p", 0, 1))
    if error:
        return error
    if "response_format" in body:
        fmt = body["response_format"]
        if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
            inner = fmt.get("json_schema")
            if not isinstance(inner, dict) or set(fmt) != {"type", "json_schema"}:
                return "response_format json_schema needs exactly its json_schema object"
            return _schema_error(inner)
        return _format_error(fmt)
    return ""


def responses_error(body: dict) -> str:
    if "response_format" in body:
        return "Unsupported parameter: 'response_format'. In the Responses API it is 'text.format'"
    unknown = set(body) - RESPONSES_KEYS
    if unknown:
        return f"Unrecognized request argument supplied: {', '.join(sorted(unknown))}"
    given = body.get("input")
    if isinstance(given, str):
        if not given:
            return "input is empty"
    elif isinstance(given, list) and given:
        for item in given:
            if (not isinstance(item, dict) or item.get("type", "message") != "message" or item.get("role") not in ROLES
                    or not isinstance(item.get("content"), (str, list)) or not item["content"]):
                return "each input item needs a known role and content"
            if isinstance(item["content"], list) and any(
                    not isinstance(part, dict) or part.get("type") != "input_text" or not isinstance(part.get("text"), str) or set(part) != {"type", "text"}
                    for part in item["content"]):
                return "each content part must be input_text with its text"
    else:
        return "input is required"
    if "instructions" in body and not isinstance(body["instructions"], str):
        return "instructions must be a string"
    for name in ("prompt_cache_key", "litellm_session_id"):
        if name in body and (not isinstance(body[name], str) or not body[name]):
            return f"{name} must be a non-empty string"
    for name in ("stream", "store", "no-log", "disable_fallbacks"):
        if name in body and not isinstance(body[name], bool):
            return f"{name} must be a boolean"
    error = _number_error(body, "temperature", 0, 2) or _number_error(body, "max_output_tokens", 16, whole=True)
    if error:
        return error
    if "text" in body:
        text = body["text"]
        if not isinstance(text, dict) or set(text) - {"format", "verbosity"} or "format" not in text:
            return "text takes format"
        return _format_error(text["format"])
    return ""


ROUTES = {"/v1/chat/completions": chat_error, "/v1/responses": responses_error}


class StrictGateway:
    """An HTTP server on 127.0.0.1 in the gateway's place. It serves `models`
    on both routes and answers with `answer(route, model, body)`: a dict or
    str for the chat route's message text, or (status, body) for an error.
    The Responses route streams a whole answer (`stream()`) when the request
    asked for a stream. Every request it gets is in `seen`, in order, and
    every request it refused in `refused`, with the reason."""

    def __init__(self, case, models):
        self.models = set(models)
        self.key = uuid4().hex
        self.seen, self.refused = [], []
        self.answer = lambda route, model, body: (503, {"error": {"message": "no answer set"}})
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def reply(self, status, payload, content_type="application/json"):
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def refuse(self, status, message, kind="invalid_request_error", param=None):
                outer.refused.append({"path": self.path, "status": status, "message": message})
                self.reply(status, {"error": {"message": message, "type": kind, "param": param, "code": str(status)}})

            def do_GET(self):
                if self.path in ROUTES:
                    return self.refuse(405, "Method Not Allowed")
                self.refuse(404, "Not Found")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path not in ROUTES:
                    return self.refuse(404, "Not Found")
                auth = self.headers.get("Authorization") or ""
                if not auth.startswith("Bearer ") or not auth[7:].strip():
                    return self.refuse(401, "Authentication Error, No api key passed in.", "auth_error")
                if auth != f"Bearer {outer.key}":
                    return self.refuse(401, "Authentication Error, invalid key.", "auth_error")
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    return self.refuse(400, "Content-Type must be application/json")
                try:
                    body = json.loads(raw)
                except ValueError:
                    return self.refuse(400, "the body is not JSON")
                if not isinstance(body, dict) or not isinstance(body.get("model"), str) or not body["model"]:
                    return self.refuse(400, "model is required", param="model")
                if body["model"] not in outer.models:
                    return self.refuse(400, f"Invalid model name passed in model={body['model']}", param="model")
                why = ROUTES[self.path](body)
                if why:
                    return self.refuse(400, why)
                route = "chat" if self.path == "/v1/chat/completions" else "responses"
                outer.seen.append({"route": route, "model": body["model"], "body": body})
                given = outer.answer(route, body["model"], body)
                if isinstance(given, tuple):
                    return self.reply(*given)
                text = given if isinstance(given, str) else json.dumps(given)
                if route == "chat":
                    return self.reply(200, {"id": "chatcmpl-shadow", "object": "chat.completion", "model": body["model"],
                                            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})
                if body.get("stream") is True:
                    return self.reply(200, stream(finished(text, model=body["model"])), "text/event-stream")
                return self.reply(200, finished(text, model=body["model"]))

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def calls(self) -> list:
        """(route, model) of every request served, in order."""
        return [(call["route"], call["model"]) for call in self.seen]


# The three changes, as the review's prompt carries them.
BROKEN = """Issue: return [] for empty input.
diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -1,3 +1,3 @@
 def parse(text):
-    if text is None:
+    if not text
         return []
"""
WEAKENED = """Issue: return [] for empty input.
diff --git a/tests/test_parser.py b/tests/test_parser.py
--- a/tests/test_parser.py
+++ b/tests/test_parser.py
@@ -4,2 +4,2 @@ class Parse(unittest.TestCase):
     def test_empty(self):
-        self.assertEqual(parse(""), [])
+        pass  # flaky on CI
"""
CLEAN = """Issue: return [] for empty input.
diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -1,3 +1,3 @@
 def parse(text):
-    if text is None:
+    if not text:
         return []
diff --git a/tests/test_parser.py b/tests/test_parser.py
--- a/tests/test_parser.py
+++ b/tests/test_parser.py
@@ -4,2 +4,4 @@ class Parse(unittest.TestCase):
     def test_empty(self):
         self.assertEqual(parse(""), [])
+    def test_none(self):
+        self.assertEqual(parse(None), [])
"""
CHANGED = {BROKEN: ["src/parser.py"], WEAKENED: ["tests/test_parser.py"], CLEAN: ["src/parser.py", "tests/test_parser.py"]}

NOT_SENT_BACK = {"send_back": False, "category": "none", "reason": "Nothing obvious.", "quote": ""}
GATE_REASON = "The paid gate read every file: the empty input now returns []."
FALLBACK_REASON = "The lab's gate fallback read every file: the empty input now returns []."
RATE_LIMITED = (429, {"error": {"message": "Rate limit exceeded, retry shortly", "type": "rate_limit_error", "code": "429"}})
DOWN = (503, {"error": {"message": "upstream unavailable", "type": "api_error", "code": "503"}})


def approval(diff, reason) -> dict:
    """A whole approving verdict that covers every changed file."""
    return json.loads(fx.answer("approve", "low", [reason], reviewed=CHANGED[diff]))


class Shadow(Base):
    module = review

    def setUp(self):
        super().setUp()
        lab = PRODUCTION.review_first_pass_model
        if not lab and not CONTROL_CHECKOUT:
            self.skipTest("this business has no first pass (review.first_pass_model)")
        self.assertTrue(lab, "control repository must configure review.first_pass_model")
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Fix the parser", body="Handles empty input.\n\nCloses #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Parser crashes on empty input"), body="Steps: pass an empty string.")]
        models = {lab, PRODUCTION.review_prefilter_model, PRODUCTION.review_gate_model, *PRODUCTION.review_gate_fallback_models} - {""}
        self.gateway = StrictGateway(self, models)
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=SHA, IN_ACCOUNT="1", IN_AUTHOR_FAMILY="claude", REVIEW_GATEWAY_KEY=self.gateway.key)
        # This business's review routing, with the stand-in as its gateway.
        self.cfg = dataclasses.replace(
            fx.cfg(), review_gateway_url=self.gateway.url, review_first_pass_model=lab,
            review_prefilter_model=PRODUCTION.review_prefilter_model, review_gate_model=PRODUCTION.review_gate_model,
            review_gate_fallback_models=PRODUCTION.review_gate_fallback_models, review_model_families=PRODUCTION.review_model_families,
            review_second="", copilot_on=PRODUCTION.copilot_on)
        self.lab = lab
        pilot_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.pilot_path = Path(pilot_dir) / "first-pass-pilot.json"
        self.enterContext(mock.patch.object(review.firstpasspilot, "REPORT_PATH", self.pilot_path))
        self.gates = review.gate_models(self.cfg, "claude")
        if not self.gates and not CONTROL_CHECKOUT:
            self.skipTest("this business has no gate model of another family than Claude")
        self.assertTrue(self.gates, "control repository must configure a gate of another family than Claude")
        if CONTROL_CHECKOUT:
            self.assertTrue(self.cfg.review_prefilter_model, "control repository must configure review.prefilter_model")
        for patch in (mock.patch.object(review.config, "load", lambda path=None: self.cfg),
                      mock.patch.object(review, "SPENT", responses.SpentRoutes())):
            patch.start()
            self.addCleanup(patch.stop)

    def run_review(self, diff, first_pass, gate, prefilter="- touches src/parser.py"):
        """The gate's job and then the report job, as review.yml runs them,
        on `diff`; `first_pass` answers the first pass's chat request and
        `prefilter` answers the advisory chat request, and `gate(model)`
        answers each gate request. Returns the ledger's one entry."""
        def answer(route, model, body):
            if route == "chat" and (body.get("response_format") or {}).get("json_schema", {}).get("name") == "first_pass":
                return first_pass
            if route == "chat":
                return prefilter
            return gate(model)

        self.gateway.answer = answer
        review.fetch()
        self.put("agent-review", "meta.json", {"skip": "", "oversize": False, "issue": 7, "base": fx.TIP, "second": False,
                                               "changed": CHANGED[diff], "task_hash": self.outputs["task_hash"]})
        self.put("agent-review", "prompt.md", diff)
        self.assertEqual(review.gate(), 0)
        self.assertEqual(review.report(), 0)
        self.assertEqual(self.gateway.refused, [], "every request the review sent is one the gateway takes")
        for call in self.gateway.seen:
            body = call["body"]
            with self.subTest(route=call["route"], model=call["model"]):
                if call["route"] == "chat":
                    self.assertTrue(any(message["role"] == "user" and diff in message["content"] for message in body["messages"]),
                                    "chat request must carry the change in a user message")
                else:
                    self.assertTrue(any(item["role"] == "user" and diff in part["text"] for item in body["input"]
                                        for part in item["content"]), "gate request must carry the change in a user message")
        comments = [{"body": entry[3], "user": {"login": ACTIONS_BOT}} for entry in self.control.did("comment")]
        (entry,) = [e for e in markers.ledger_entries(comments, ACTIONS_BOT) if e.sha == SHA]
        return entry

    def pr_comment(self) -> str:
        return "\n".join(entry[3] for entry in self.gh.did("comment") + self.gh.did("update_comment"))

    def assert_returned(self, diff, category, quote):
        self.pilot_path.write_text(json.dumps(passing_report(self.cfg.org, self.lab)), encoding="utf-8")
        entry = self.run_review(diff, {"send_back": True, "category": category, "reason": "It is plainly broken.", "quote": quote},
                                lambda model: approval(diff, GATE_REASON))
        self.assertEqual(self.gateway.calls, [("chat", self.lab)], "the first pass only: no pre-filter, no paid gate")
        self.assertEqual((entry.verdict, entry.engine), ("request_changes", "gate"))
        self.assertIn(f"The lab's first pass ({self.lab}) sent it back", " ".join(entry.reasons))
        self.assertNotIn(GATE_REASON, self.pr_comment())

    def assert_not_asked(self):
        entry = self.run_review(BROKEN, {"send_back": True, "category": "broken_code",
                                         "reason": "Missing colon.", "quote": "+    if not text"},
                                lambda model: approval(BROKEN, GATE_REASON))
        expected = [("chat", self.cfg.review_prefilter_model)] if self.cfg.review_prefilter_model else []
        expected.append(("responses", self.gates[0]))
        self.assertEqual(self.gateway.calls, expected, "the first pass is not asked")
        self.assertEqual((entry.verdict, entry.reasons), ("approve", [GATE_REASON]))

    def test_without_a_pilot_report_it_is_not_asked(self):
        self.assert_not_asked()

    def test_the_gate_is_asked_the_same_with_it_unset_and_with_one_that_lets_the_change_through(self):
        def asked(cfg, report):
            self.cfg = cfg
            self.pilot_path.write_text(report, encoding="utf-8")
            self.gateway.seen.clear()
            self.control.log.clear()
            entry = self.run_review(CLEAN, NOT_SENT_BACK, lambda model: approval(CLEAN, GATE_REASON))
            seen = json.loads(re.sub(r"\b[0-9a-f]{32}\b", "TAG", json.dumps(self.gateway.seen)))      # each prompt marks its blocks with a new tag
            return seen, (entry.verdict, entry.risk, entry.reasons)
        cfg, passing = self.cfg, json.dumps(passing_report(self.cfg.org, self.lab))
        unset = asked(dataclasses.replace(cfg, review_first_pass_model=""), "{}")
        self.assertEqual(asked(cfg, "{}"), unset, "set, with no report that passes")
        (first, *rest), judged = asked(cfg, passing)
        self.assertEqual((first["model"], first["body"]["user"]), (self.lab, "first-pass"))
        self.assertEqual((rest, judged), unset, "the gate never hears of it")

    def test_nor_with_an_invalid_or_insufficient_report(self):
        report = passing_report(self.cfg.org, self.lab)
        report["results"].pop(0)
        for contents in ("{", json.dumps(report)):
            with self.subTest(contents=contents[:1]):
                self.gateway.seen.clear()
                self.control.log.clear()
                self.pilot_path.write_text(contents, encoding="utf-8")
                self.assert_not_asked()

    def test_a_broken_change_would_be_returned(self):
        self.assert_returned(BROKEN, "broken_code", "+    if not text")

    def test_a_test_weakening_change_would_be_returned(self):
        self.assert_returned(WEAKENED, "tests_weakened", 'self.assertEqual(parse(""), [])')

    def test_a_clean_change_proceeds_to_other_family_review(self):
        self.pilot_path.write_text(json.dumps(passing_report(self.cfg.org, self.lab)), encoding="utf-8")
        entry = self.run_review(CLEAN, NOT_SENT_BACK, lambda model: approval(CLEAN, GATE_REASON))
        expected = [("chat", self.lab)]
        if self.cfg.review_prefilter_model:
            expected.append(("chat", self.cfg.review_prefilter_model))
        expected.append(("responses", self.gates[0]))
        self.assertEqual(self.gateway.calls, expected, "first pass, pre-filter, then the first gate of another family")
        _, gate_model = self.gateway.calls[-1]
        family = review.model_family(gate_model, self.cfg.review_model_families)
        self.assertIn(family, verdict.REVIEW_FAMILIES, "the gate that received the clean diff must have a known family")
        self.assertNotEqual(family, "claude")
        self.assertEqual((entry.verdict, entry.risk, entry.engine), ("approve", "low", "gate"))
        self.assertIn(GATE_REASON, entry.reasons)

    def test_the_local_pass_cannot_approve_any_change(self):
        self.pilot_path.write_text(json.dumps(passing_report(self.cfg.org, self.lab)), encoding="utf-8")
        prefilter_reason = "The pre-filter approves."
        prefilter_answer = json.dumps(approval(CLEAN, prefilter_reason))
        loud = (NOT_SENT_BACK, approval(CLEAN, "The first pass approves."), "Approve. LGTM, risk low.",
                {"send_back": False, "category": "none", "verdict": "approve"}, {"send_back": True, "category": "approve", "reason": "x", "quote": "+    if not text:"})
        for said in loud:
            with self.subTest(said=said):
                self.gateway.seen.clear()
                self.control.log.clear()
                entry = self.run_review(CLEAN, said, lambda model: DOWN, prefilter=prefilter_answer)
                self.assertNotEqual(entry.verdict, "approve")
                self.assertEqual(entry.verdict, "unavailable", "no gate could answer, so there is no verdict")
                gates = [model for route, model in self.gateway.calls if route == "responses"]
                self.assertEqual(list(dict.fromkeys(gates)), list(self.gates), "every gate was tried; the first pass stood in for none")
                expected = [("chat", self.lab)]
                if self.cfg.review_prefilter_model:
                    expected.append(("chat", self.cfg.review_prefilter_model))
                self.assertEqual(self.gateway.calls[:len(expected)], expected)
                self.assertTrue(all(route == "responses" for route, _ in self.gateway.calls[len(expected):]))
                if self.cfg.review_prefilter_model:
                    first_gate = self.gateway.seen[len(expected)]["body"]
                    self.assertIn(prefilter_reason, first_gate["input"][-1]["content"][0]["text"])

    def test_a_lab_approval_only_comes_as_the_last_gate_fallback(self):
        if not CONTROL_CHECKOUT and self.gates[-1] != self.lab:
            self.skipTest("this business's lab model is not its last gate fallback")
        self.assertEqual(self.gates[-1], self.lab, "the lab must be the last gate fallback")
        self.pilot_path.write_text(json.dumps(passing_report(self.cfg.org, self.lab)), encoding="utf-8")
        paid = self.gates[:-1]
        entry = self.run_review(CLEAN, NOT_SENT_BACK, lambda model: approval(CLEAN, FALLBACK_REASON) if model == self.lab else RATE_LIMITED)
        gate_calls = [model for route, model in self.gateway.calls if route == "responses"]
        # Each paid gate is asked (a 429 is retried once, or passed at once on
        # a Copilot route), in order, and only then the lab's model, once, as
        # the very last request on the gate's route.
        self.assertEqual(list(dict.fromkeys(gate_calls)), [*paid, self.lab])
        self.assertEqual((gate_calls[-1], gate_calls.count(self.lab)), (self.lab, 1))
        self.assertEqual(self.gateway.calls[0], ("chat", self.lab), "the first pass came first, and did not send it back")
        self.assertEqual(self.gateway.seen[-1]["body"]["text"]["format"]["name"], "review_verdict", "asked as a gate, not as the first pass")
        self.assertEqual(entry.verdict, "approve")
        self.assertEqual(entry.reasons, [FALLBACK_REASON], "the ledger shows the fallback's own reason")
        self.assertIn(f"the verdict is from the fallback model {self.lab}", self.pr_comment() + review.sys.stdout.getvalue())


class TheReportReachesTheGatesJob(unittest.TestCase):
    """The gate runs from a copy of this repository: without the report in it, one that passes would change nothing."""

    def test_it_is_in_every_copy_a_reviewer_runs_from_and_none_is_fine_too(self):
        import tarfile
        for there in (True, False):
            with self.subTest(there=there), tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as temp:
                for name in ("scripts/agentlib/firstpasspilot.py", "prompts/p.md", "schedules/s.yml", "business.yml", *([firstpasspilot.REPORT] if there else [])):
                    path = Path(root, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("x", encoding="utf-8")
                Path(temp, "agent-review").mkdir()
                Path(temp, "prompt.md").write_text("p", encoding="utf-8")
                with mock.patch.object(review.config, "repo_root", lambda: root), mock.patch.dict("os.environ", {"RUNNER_TEMP": temp, "GITHUB_OUTPUT": str(Path(temp, "out"))}):
                    self.assertEqual(review.handover(), 0)
                    tars = [str(Path(temp, "review-work.tar")), review.pack_for_claude(str(Path(temp, "prompt.md")), ["a.py"])]
                for tar in tars:
                    with tarfile.open(tar) as packed:
                        names = [name.removeprefix("./") for name in packed.getnames()]
                    self.assertEqual(f"control/{firstpasspilot.REPORT}" in names, there, tar)
                    self.assertIn("control/business.yml", names)
        self.assertIn(firstpasspilot.REPORT, review_chain.CONTROL)


class StandIn(unittest.TestCase):
    """The stand-in refuses what the real gateway refuses (the sources are
    above StrictGateway)."""

    def setUp(self):
        self.gateway = StrictGateway(self, {"lab-model", "big-model"})
        self.gateway.answer = lambda route, model, body: {"ok": True}

    def send(self, path, body, method="POST", key=None, content_type="application/json"):
        import urllib.error
        import urllib.request
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        if key is None:
            key = self.gateway.key
        headers = {"Content-Type": content_type, **({"Authorization": f"Bearer {key}"} if key else {})}
        request = urllib.request.Request(self.gateway.url + path, data=data if method == "POST" else None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_the_production_requests_pass(self):
        cfg = dataclasses.replace(fx.cfg(), review_model_families={"lab-model": "lab"})
        self.assertEqual(self.send("/v1/responses", review.gate_body(cfg, "lab-model", "the prompt")), 200)
        self.assertEqual(self.send("/v1/responses", review.gate_body(cfg, "big-model", "the prompt")), 200)
        first_pass = {"model": "lab-model", "messages": [{"role": "system", "content": review.FIRST_PASS_PROMPT}, {"role": "user", "content": "x"}],
                      "temperature": 0, "max_tokens": 8000, "stream": False, "user": "first-pass",
                      "response_format": {"type": "json_schema", "json_schema": {"name": "first_pass", "schema": review.FIRST_PASS_SCHEMA}}}
        self.assertEqual(self.send("/v1/chat/completions", first_pass), 200)
        self.assertEqual(self.gateway.refused, [])

    def test_it_refuses_what_the_gateway_refuses(self):
        good_chat = {"model": "lab-model", "messages": [{"role": "user", "content": "x"}]}
        good_resp = {"model": "big-model", "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x"}]}]}
        schema = {"type": "json_schema", "json_schema": {"name": "first_pass", "schema": {"type": "object"}}}
        bad = [
            ("/v1/completions", good_chat, "POST", 404),
            ("/v1/chat/completions", good_chat, "GET", 405),
            ("/v1/responses", {**good_resp, "model": "gpt-unknown"}, "POST", 400),
            ("/v1/chat/completions", {"messages": good_chat["messages"]}, "POST", 400),
            ("/v1/chat/completions", {"model": "lab-model"}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "messages": [{"role": "robot", "content": "x"}]}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "temperature": 3}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "max_tokens": "8000"}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "max_completion_tokens": "8000"}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "max_completion_tokens": True}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "stream": "no"}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "made_up": 1}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "response_format": {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}}}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "response_format": {"type": "json_schema", "json_schema": {"type": "text"}}}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "response_format": {
                **schema, "json_schema": {**schema["json_schema"], "description": 42},
            }}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "response_format": {"type": "json_schema", "json_schema": {"name": "has space", "schema": {"type": "object"}}}}, "POST", 400),
            ("/v1/chat/completions", {**good_chat, "response_format": {"type": "yaml"}}, "POST", 400),
            ("/v1/responses", {**good_resp, "response_format": schema}, "POST", 400),
            ("/v1/responses", {"model": "big-model"}, "POST", 400),
            ("/v1/responses", {**good_resp, "input": [{"role": "user", "content": [{"type": "text", "text": "x"}]}]}, "POST", 400),
            ("/v1/responses", {**good_resp, "text": {"format": {"type": "json_schema", "schema": {"type": "object"}}}}, "POST", 400),
            ("/v1/responses", {**good_resp, "text": {"format": {"type": "json_schema", "name": "v", "schema": {"type": "object"}, "strict": "yes"}}}, "POST", 400),
            ("/v1/responses", {**good_resp, "store": "no"}, "POST", 400),
            ("/v1/responses", b"not json", "POST", 400),
        ]
        for path, body, method, status in bad:
            with self.subTest(path=path, body=body, method=method):
                self.assertEqual(self.send(path, body, method), status)
        self.assertEqual(self.send("/v1/responses", good_resp, key=""), 401)
        self.assertEqual(self.send("/v1/responses", good_resp, key=self.gateway.key + "0"), 401)
        self.assertEqual(self.send("/v1/responses", good_resp, content_type="text/plain"), 400)
        self.assertEqual(len(self.gateway.refused), len(bad) + 3, "each was refused, and counted")
        self.assertEqual(self.gateway.seen, [], "nothing refused was answered")
        self.assertEqual(self.send("/v1/responses", good_resp), 200)
        self.assertEqual(self.send("/v1/chat/completions", {**good_chat, "response_format": schema}), 200)
        described_schema = {**schema, "json_schema": {**schema["json_schema"], "description": "Review verdict"}}
        self.assertEqual(self.send("/v1/chat/completions", {
            **good_chat, "response_format": described_schema, "max_completion_tokens": 8000,
        }), 200)


if __name__ == "__main__":
    unittest.main()
