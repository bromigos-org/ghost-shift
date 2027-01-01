"""A skeptic of another family challenges a scout's drafts before filing
(ticket 2988; agentlib/skeptic.py; docs/schedules.md, "The skeptic's
verdicts").

The stand-in gateway below refuses what the OpenAI chat-completions contract
refuses (route, verb, bearer key, unknown or missing fields, each role's
required fields and content types). That contract is an extract of OpenAI's published OpenAPI
description, kept next to this test with where and when it was read:
tests/fixtures/openai-chat-completions-contract.json. The lab's gateway was
not called from here."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import skeptic, tickets  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "fixtures", "openai-chat-completions-contract.json"), encoding="utf-8") as handle:
    CONTRACT = json.load(handle)
KEY = "gateway-test-value"
# The stand-in is a server on this machine, reached directly: a proxy the environment names never sees 127.0.0.1.
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
# The scout's family, and the models in the order the skeptic would be picked from: never the writer's family.
WRITER = "claude"
FAMILIES = {"gpt-6.2-sol": "gpt", "hive": "lab"}
MODELS = skeptic.candidates(WRITER, ("copilot-claude-sonnet-5.5", "gpt-6.2-sol", "hive"), FAMILIES)


def JSON_TYPE(value) -> str:
    """The JSON Schema type name of a decoded value, for the contract's `content` types."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    return {str: "string", list: "array", dict: "object", float: "number"}.get(type(value), "number")


def refusal(status: int, message: str, param=None) -> tuple[int, dict]:
    """The contract's ErrorResponse: {"error": {"message", "type", "param", "code"}}."""
    return status, {"error": {"message": message, "type": "invalid_request_error", "param": param, "code": None}}


def refused(path: str, method: str, authorization: str, raw: bytes):
    """What the contract refuses, as (status, body); None when the request is one it takes."""
    if path != CONTRACT["path"]:
        return refusal(404, f"Unknown route {path}")
    if method != CONTRACT["method"]:
        return refusal(404, f"{method} is not served on {path}")
    if not authorization.startswith("Bearer ") or not authorization[len("Bearer "):].strip():
        return refusal(401, "You didn't provide an API key.")
    try:
        body = json.loads(raw)
    except ValueError:
        return refusal(400, "We could not parse the JSON body of your request.")
    if not isinstance(body, dict):
        return refusal(400, "The body must be an object.")
    unknown = sorted(set(body) - set(CONTRACT["request_properties"]))
    if unknown:
        return refusal(400, f"Unrecognized request argument supplied: {unknown[0]}", unknown[0])
    for name in CONTRACT["request_required"]:
        if name not in body:
            return refusal(400, f"Missing required parameter: '{name}'.", name)
    if not isinstance(body["model"], str) or not body["model"]:
        return refusal(400, "model must be a string", "model")
    messages = body["messages"]
    if not isinstance(messages, list) or len(messages) < CONTRACT["messages_min_items"]:
        return refusal(400, "messages must be a non-empty array", "messages")
    for n, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") not in CONTRACT["message_roles"]:
            return refusal(400, f"Invalid value for messages[{n}].role", f"messages[{n}].role")
        role = message["role"]
        for field in CONTRACT["message_required"][role]:
            if field not in message:
                return refusal(400, f"Missing required parameter: 'messages[{n}].{field}'.", f"messages[{n}].{field}")
        if "content" in message and JSON_TYPE(message["content"]) not in CONTRACT["message_content_types"][role]:
            return refusal(400, f"Invalid type for 'messages[{n}].content'.", f"messages[{n}].content")
        if isinstance(message.get("content"), list):
            said = bad_parts(message["content"], role, f"messages[{n}].content")
            if said:
                return said
        for field in ("tool_call_id", "name"):
            if field in CONTRACT["message_required"][role] and not isinstance(message[field], str):
                return refusal(400, f"Invalid type for 'messages[{n}].{field}'.", f"messages[{n}].{field}")
    for name, types in CONTRACT["request_field_types"].items():
        kind = JSON_TYPE(body.get(name))
        # JSON Schema: every integer is also a number.
        if name in body and kind not in types and not (kind == "integer" and "number" in types):
            return refusal(400, f"Invalid type for '{name}': expected {' or '.join(types)}.", name)
    temperature = body.get("temperature")
    if temperature is not None and not CONTRACT["temperature"]["minimum"] <= temperature <= CONTRACT["temperature"]["maximum"]:
        return refusal(400, "temperature out of range", "temperature")
    return None


def bad_parts(parts: list, role: str, where: str):
    """The contract's content-part arrays: at least one part, each an object
    of a `type` the role allows, carrying that type's field with its type."""
    if len(parts) < CONTRACT["content_array_min_items"]:
        return refusal(400, f"'{where}' must hold at least one content part.", where)
    for n, part in enumerate(parts):
        kind = part.get("type") if isinstance(part, dict) else None
        if kind not in CONTRACT["content_part_types"].get(role, []):
            return refusal(400, f"Invalid value for '{where}[{n}].type'.", f"{where}[{n}].type")
        for field, wanted in CONTRACT["content_part_fields"][kind].items():
            if field not in part:
                return refusal(400, f"Missing required parameter: '{where}[{n}].{field}'.", f"{where}[{n}].{field}")
            if JSON_TYPE(part[field]) != wanted:
                return refusal(400, f"Invalid type for '{where}[{n}].{field}'.", f"{where}[{n}].{field}")
        nested = CONTRACT["content_part_nested"].get(kind)
        if nested is not None:
            said = bad_nested(part[kind], nested, f"{where}[{n}].{kind}")
            if said:
                return said
    return None


def bad_nested(value: dict, schema: dict, where: str):
    """The object inside an image, audio or file part: its required fields
    present, each field of its declared type, and an enum field one of its values."""
    for field in schema["required"]:
        if field not in value:
            return refusal(400, f"Missing required parameter: '{where}.{field}'.", f"{where}.{field}")
    for field, item in value.items():
        # The spec sets no additionalProperties here: a field it does not name is not refused.
        wanted = schema["types"].get(field)
        if wanted is not None and JSON_TYPE(item) != wanted:
            return refusal(400, f"Invalid type for '{where}.{field}'.", f"{where}.{field}")
        if field in schema["enums"] and item not in schema["enums"][field]:
            return refusal(400, f"Invalid value for '{where}.{field}'.", f"{where}.{field}")
    return None


def completion(content, finish="stop", model="m"):
    """The contract's CreateChatCompletionResponse (id, object, created, model, choices[index, message, finish_reason, logprobs])."""
    assert finish in CONTRACT["finish_reasons"]
    return 200, {"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": model,
                 "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish, "logprobs": None}]}


class Gateway:
    """A stand-in for the model gateway's OpenAI-compatible route: refuses
    what the contract refuses, else answers each model with the next of its
    `replies` ((status, body)); keeps every request it was sent."""

    def __init__(self, case, replies: dict):
        self.replies, self.seen = {m: list(r) for m, r in replies.items()}, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, method):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append({"path": self.path, "method": method, "authorization": self.headers.get("Authorization") or "", "raw": raw})
                said = refused(self.path, method, self.headers.get("Authorization") or "", raw)
                if said is None:
                    model = json.loads(raw)["model"]
                    queue = outer.replies.get(model)
                    said = queue.pop(0) if queue else refusal(404, f"The model `{model}` does not exist.", "model")
                status, payload = said
                # A body given as bytes goes out as it is: a reply that is not JSON at all.
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                self._answer("POST")

            def do_GET(self):
                self._answer("GET")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def models(self) -> list[str]:
        return [json.loads(s["raw"])["model"] for s in self.seen]


def draft(title: str) -> dict:
    return {"title": title, "kind": "feature", "repo": "agents", "why": f"{title}, from a post.", "acceptance": "a test passes"}


DIGEST = "## TL;DR\n\n- Two ideas this run. [src: https://example.com/post]\n\n## For the page\n\n- Two ideas. [src: https://example.com/post]\n"


def answer_with(*titles) -> str:
    return DIGEST + "\n```json\n" + json.dumps([draft(t) for t in titles]) + "\n```\n"


def call(gateway):
    return skeptic.gateway_call(gateway.url, KEY, DIRECT)


SOURCES = {"https://example.com/post": "The post: a skeptic agent tries to disprove each finding. Résumé ✓ kept whole."}


def verdicts(*items) -> str:
    return "```json\n" + json.dumps(list(items)) + "\n```"


class StandIn(unittest.TestCase):
    """The stand-in refuses what the contract refuses, and takes the request the skeptic sends."""

    def post(self, gateway, body, path="/v1/chat/completions", method="POST", key=KEY):
        request = urllib.request.Request(gateway.url + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                         headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
        try:
            with DIRECT(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_the_contract_is_an_extract_of_the_published_spec(self):
        self.assertTrue(CONTRACT["source"].startswith("https://raw.githubusercontent.com/openai/openai-openapi/"))
        self.assertEqual((CONTRACT["spec_version"], CONTRACT["read"]), ("2.3.0", "2026-12-27"))
        self.assertEqual(CONTRACT["request_required"], ["messages", "model"])

    def test_it_refuses_what_the_contract_refuses(self):
        gateway = Gateway(self, {"m": [completion("x")] * 2})
        good = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        cases = [
            (dict(good), "/v1/completions", "POST", KEY, 404),
            (None, "/v1/chat/completions", "GET", KEY, 404),
            (dict(good), "/v1/chat/completions", "POST", "", 401),
            ({**good, "tools_please": True}, "/v1/chat/completions", "POST", KEY, 400),
            ({"messages": good["messages"]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m"}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": []}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": ["hi"]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "boss", "content": "hi"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "user"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "user", "content": 7}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "system", "content": None}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "tool"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "tool", "content": "42"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "tool", "tool_call_id": "call_1"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "tool", "content": "42", "tool_call_id": 1}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "function", "content": "42"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({"model": "m", "messages": [{"role": "developer"}]}, "/v1/chat/completions", "POST", KEY, 400),
            ({**good, "temperature": 3}, "/v1/chat/completions", "POST", KEY, 400),
            ({**good, "max_tokens": "many"}, "/v1/chat/completions", "POST", KEY, 400),
            ({**good, "model": "unknown"}, "/v1/chat/completions", "POST", KEY, 404),
        ]
        for body, path, method, key, status in cases:
            got, payload = self.post(gateway, body, path, method, key)
            self.assertEqual(got, status, (body, path, method))
            self.assertEqual(set(payload["error"]), {"message", "type", "param", "code"})
        self.assertEqual(self.post(gateway, good)[0], 200)
        # And what the contract takes, each role with only its required fields.
        taken = [{"role": "assistant"}, {"role": "tool", "content": [{"type": "text", "text": "42"}], "tool_call_id": "call_1"},
                 {"role": "function", "content": None, "name": "f"}, {"role": "developer", "content": "be brief"}]
        self.assertEqual(self.post(gateway, {"model": "m", "messages": taken})[0], 200)

    def test_it_refuses_bad_content_parts_and_field_types(self):
        gateway = Gateway(self, {"m": [completion("x")] * 3})
        good = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}

        def user(content):
            return {"model": "m", "messages": [{"role": "user", "content": content}]}

        cases = [
            user([]),
            user(["hi"]),
            user([7]),
            user([{"text": "hi"}]),
            user([{"type": "video", "text": "hi"}]),
            user([{"type": "text"}]),
            user([{"type": "text", "text": 7}]),
            user([{"type": "image_url", "image_url": "https://example.com/a.png"}]),
            user([{"type": "image_url", "image_url": {}}]),
            user([{"type": "image_url", "image_url": {"url": 7}}]),
            user([{"type": "image_url", "image_url": {"url": "u", "detail": "huge"}}]),
            user([{"type": "input_audio", "input_audio": {}}]),
            user([{"type": "input_audio", "input_audio": {"data": "AAAA"}}]),
            user([{"type": "input_audio", "input_audio": {"format": "wav"}}]),
            user([{"type": "input_audio", "input_audio": {"data": 7, "format": "wav"}}]),
            user([{"type": "input_audio", "input_audio": {"data": "AAAA", "format": "ogg"}}]),
            user([{"type": "file", "file": {"file_id": 7}}]),
            user([{"type": "text", "text": "hi"}, {"type": "refusal", "refusal": "no"}]),
            {"model": "m", "messages": [{"role": "system", "content": [{"type": "image_url", "image_url": {"url": "u"}}]}]},
            {"model": "m", "messages": [{"role": "developer", "content": [{"type": "input_audio", "input_audio": {}}]}]},
            {"model": "m", "messages": [{"role": "tool", "content": [{"type": "refusal", "refusal": "no"}], "tool_call_id": "call_1"}]},
            {"model": "m", "messages": [{"role": "assistant", "content": [{"type": "image_url", "image_url": {"url": "u"}}]}]},
            {**good, "model": 7},
            {**good, "stream": "false"},
            {**good, "stream": 0},
            {**good, "user": 7},
            {**good, "max_tokens": 1.5},
            {**good, "max_tokens": True},
            {**good, "temperature": "0"},
            {**good, "temperature": True},
        ]
        for body in cases:
            got, payload = self.post(gateway, body)
            self.assertEqual(got, 400, body)
            self.assertEqual(set(payload["error"]), {"message", "type", "param", "code"})
        # What it takes: typed parts of the kinds each role allows, and each field of its declared type.
        taken = [{"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "u"}},
                                              {"type": "image_url", "image_url": {"url": "u", "detail": "low"}},
                                              {"type": "input_audio", "input_audio": {"data": "AAAA", "format": "mp3"}},
                                              {"type": "file", "file": {}}, {"type": "file", "file": {"file_id": "f"}}]},
                 {"role": "system", "content": [{"type": "text", "text": "be brief"}]},
                 {"role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}]
        self.assertEqual(self.post(gateway, {"model": "m", "messages": taken})[0], 200)
        self.assertEqual(self.post(gateway, {**good, "stream": False, "user": "u", "max_tokens": 10, "temperature": 0})[0], 200)
        self.assertEqual(self.post(gateway, {**good, "stream": None, "user": None, "max_tokens": None, "temperature": 0.5})[0], 200)

    def test_the_skeptic_request_is_one_the_contract_takes(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [completion(verdicts({"draft": 1, "verdict": "survives", "reason": "Not done yet."}))]})
        skeptic.challenge(answer_with("Add a check"), call(gateway), ["gpt-6.2-sol"])
        (seen,) = gateway.seen
        self.assertIsNone(refused(seen["path"], seen["method"], seen["authorization"], seen["raw"]))
        body = json.loads(seen["raw"])
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertIn("Add a check", body["messages"][1]["content"])




class Supplied(unittest.TestCase):
    """The fake skeptic, of another family than the scout's, gets every draft whole and every source's text."""

    def test_the_skeptic_is_never_the_writers_family(self):
        models = ("gpt-6.2-sol", "copilot-claude-sonnet-5.5", "hive")
        self.assertEqual(MODELS, ["gpt-6.2-sol", "hive"])
        self.assertEqual(skeptic.candidates("gpt", models, FAMILIES), ["copilot-claude-sonnet-5.5", "hive"])
        self.assertEqual(skeptic.candidates("unknown", models, FAMILIES), [], "a writer of no known family has no skeptic")
        self.assertEqual(skeptic.candidates("claude", ("mystery-model",), {}), [], "a model of no known family is no skeptic")

    def test_every_draft_and_every_source_text_reaches_it_whole(self):
        long = dict(draft("Add a replay judge"), why="Long reasoning. " * 800 + "THE-END")
        sources = {**SOURCES, "https://example.org/paper": "Section 4 measured 76% true positives. " * 300 + "LAST-LINE"}
        gateway = Gateway(self, {MODELS[0]: [completion(verdicts(
            {"draft": 1, "verdict": "survives", "reason": "Nothing says we do this."},
            {"draft": 2, "verdict": "survives", "reason": "Fine."}))]})
        answer = DIGEST + "\n```json\n" + json.dumps([long, draft("Add Y")]) + "\n```\n"
        skeptic.challenge(answer, call(gateway), MODELS, sources)
        (seen,) = gateway.seen
        self.assertEqual(json.loads(seen["raw"])["model"], "gpt-6.2-sol", "the first model of another family")
        asked = json.loads(seen["raw"])["messages"][1]["content"]
        self.assertIn(json.dumps(long, ensure_ascii=False), asked, "the long draft is sent whole")
        self.assertIn(json.dumps(draft("Add Y"), ensure_ascii=False), asked)
        for address, text in sources.items():
            self.assertIn(address, asked)
            self.assertIn(text, asked, "each source's own text, whole")
        self.assertIn("## TL;DR", asked, "and the scout's digest")


class Verdicts(unittest.TestCase):
    """Only drafts that survive stay in the block; every draft's verdict and reason is in the digest."""

    def test_refuted_drafts_are_dropped_and_listed_with_their_reason(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [completion(verdicts(
            {"draft": 1, "verdict": "survives", "reason": "Nothing in the digest says we do this."},
            {"draft": 2, "verdict": "refuted", "grounds": "already done", "reason": "The digest's Already doing lists it."}))]})
        out, said = skeptic.challenge(answer_with("Add a replay judge", "Add decision records"), call(gateway), MODELS, SOURCES)
        digest, raw, _ = tickets.split_answer(out)
        self.assertEqual([d["title"] for d in raw], ["Add a replay judge"])
        self.assertIn(skeptic.HEADING, digest)
        self.assertIn('Draft 1, "Add a replay judge": survives. Nothing in the digest says we do this.', digest)
        self.assertIn('Draft 2, "Add decision records": refuted (already done), not filed. The digest\'s Already doing lists it.', digest)
        self.assertLess(digest.index(skeptic.HEADING), digest.index("## For the page"), "the page keeps only the scout's own section")
        self.assertEqual(said, ["gpt-6.2-sol: 1 of 2 draft(s) survive"])

    def test_all_refuted_leaves_no_block(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [completion(verdicts({"draft": 1, "verdict": "refuted", "grounds": "duplicate", "reason": "Same as X."}))]})
        out, _ = skeptic.challenge(answer_with("Add X"), call(gateway), MODELS, SOURCES)
        self.assertEqual(tickets.split_answer(out)[1], [])
        self.assertIn('Draft 1, "Add X": refuted (duplicate), not filed. Same as X.', out)

    def test_an_answer_without_drafts_is_left_alone(self):
        self.assertEqual(skeptic.challenge(DIGEST, lambda m, p: self.fail("asked"), MODELS, SOURCES), (DIGEST, []))


def held(case, out, n):
    digest, raw, _ = tickets.split_answer(out)
    case.assertEqual(raw, [], "nothing goes on to be filed")
    case.assertIn("Held, none filed:", digest)
    case.assertEqual(digest.count(": held"), n)
    return digest


class Held(unittest.TestCase):
    """What the skeptic would not see whole, or did not judge, is held: never cut, never filed."""

    def test_oversized_utf8_is_held_and_nothing_is_asked(self):
        room = skeptic.MAX_PROMPT_BYTES - len(skeptic.prompt(DIGEST, [draft("Add X")], {"https://example.com/post": "x"}).encode("utf-8"))
        # Fewer characters than the limit, more bytes: three bytes each.
        wide = {"https://example.com/post": "x" + "\u2713" * (room // 2)}
        out, said = skeptic.challenge(answer_with("Add X"), lambda m, p: self.fail("asked"), MODELS, wide)
        self.assertLess(len(skeptic.prompt(DIGEST, [draft("Add X")], wide)), skeptic.MAX_PROMPT_BYTES, "under the limit in characters")
        self.assertIn("bytes, more than the", held(self, out, 1))
        self.assertTrue(said[0].startswith("held all 1"))
        # The same count of characters in ASCII fits, and is asked.
        narrow = {"https://example.com/post": "x" + "y" * (room // 2)}
        gateway = Gateway(self, {"gpt-6.2-sol": [completion(verdicts({"draft": 1, "verdict": "survives", "reason": "Fine."}))]})
        out, _ = skeptic.challenge(answer_with("Add X"), call(gateway), MODELS, narrow)
        self.assertEqual([d["title"] for d in tickets.split_answer(out)[1]], ["Add X"])

    def test_an_oversized_draft_is_held_not_cut(self):
        big = dict(draft("Add X"), why="é" * skeptic.MAX_PROMPT_BYTES)
        answer = DIGEST + "\n```json\n" + json.dumps([big]) + "\n```\n"
        out, _ = skeptic.challenge(answer, lambda m, p: self.fail("asked"), MODELS, SOURCES)
        self.assertIn("shown whole", held(self, out, 1))

    def test_a_source_without_its_text_is_held(self):
        for text in ("", "   ", None):
            out, _ = skeptic.challenge(answer_with("Add X"), lambda m, p: self.fail("asked"), MODELS, {**SOURCES, "https://example.org/b": text})
            self.assertIn("no text to show the skeptic, first https://example.org/b", held(self, out, 1))

    def test_a_draft_left_unjudged_holds_every_draft(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [completion(verdicts({"draft": 1, "verdict": "survives", "reason": "Fine."}))]})
        out, _ = skeptic.challenge(answer_with("Add X", "Add Y"), call(gateway), MODELS, SOURCES)
        self.assertIn("draft(s) 2 were not judged", held(self, out, 2))

    def test_drafts_past_what_the_block_reads_are_held(self):
        titles = [f"Add idea {n}" for n in range(tickets.MAX_CANDIDATES + 1)]
        out, _ = skeptic.challenge(answer_with(*titles), lambda m, p: self.fail("asked"), MODELS, SOURCES)
        self.assertIn("would go unseen", held(self, out, tickets.MAX_CANDIDATES))

    def test_no_model_of_another_family_holds(self):
        out, _ = skeptic.challenge(answer_with("Add X"), lambda m, p: self.fail("asked"), [], SOURCES)
        self.assertIn("no model of another family", held(self, out, 1))


class FailsClosed(unittest.TestCase):
    """A reply that came and does not hold holds every draft, and is never asked of another model;
    only a gateway that cannot be reached or refuses is tried on the next one."""

    def asked_once(self, reply, drafts=("Add X",)):
        gateway = Gateway(self, {"gpt-6.2-sol": [reply],
                                 "hive": [completion(verdicts(*({"draft": n, "verdict": "survives", "reason": "Fine."} for n in range(1, len(drafts) + 1))))]})
        out, said = skeptic.challenge(answer_with(*drafts), call(gateway), MODELS, SOURCES)
        self.assertEqual(gateway.models(), ["gpt-6.2-sol"], "never passed on to the next model")
        self.assertTrue(said[0].startswith(f"held all {len(drafts)}"))
        return held(self, out, len(drafts))

    def test_a_missing_or_blank_reason_holds(self):
        for bad in ({"draft": 1, "verdict": "survives"}, {"draft": 1, "verdict": "survives", "reason": "  "}, {"draft": 1, "verdict": "survives", "reason": 7}):
            self.assertIn("gives no reason", self.asked_once(completion(verdicts(bad))))

    def test_other_bad_verdicts_hold(self):
        bad = {
            "is not one of": [{"draft": 1, "verdict": "maybe", "reason": "Unsure."}],
            "on no known grounds": [{"draft": 1, "verdict": "refuted", "grounds": "vibes", "reason": "Meh."}],
            "judged twice": [{"draft": 1, "verdict": "survives", "reason": "Fine."}, {"draft": 1, "verdict": "refuted", "grounds": "duplicate", "reason": "Dup."}],
            "between 1 and 2": [{"draft": 3, "verdict": "survives", "reason": "Fine."}],
            "was not an object": ["survives", "survives"],
        }
        for why, items in bad.items():
            self.assertIn(why, self.asked_once(completion(verdicts(*items)), ("Add X", "Add Y")), why)
        self.assertIn("no JSON list", self.asked_once(completion("I think they are all fine.")))
        self.assertIn("was not a list", self.asked_once(completion('```json\n{"draft": 1}\n```')))

    def test_a_mixed_reply_holds(self):
        refute = json.dumps([{"draft": 1, "verdict": "refuted", "grounds": "wrong evidence", "reason": "The post never says it."}])
        survive = verdicts({"draft": 1, "verdict": "survives", "reason": "On second thought, fine."})
        # A bare refutation and a fenced survival disagree: neither is the answer.
        self.assertIn("not one list", self.asked_once(completion(refute + "\n\n" + survive)))
        self.assertIn("not one list", self.asked_once(completion(survive + "\n\n" + refute)))
        # Prose beside the block is not the one list asked for either.
        self.assertIn("not one list", self.asked_once(completion("Draft 1 is refuted, really.\n\n" + survive)))
        self.assertIn("not one list", self.asked_once(completion(survive + "\nBut draft 1 is wrong.")))
        self.assertIn("not one list", self.asked_once(completion("```json\n" + refute)))

    def test_a_verdict_with_a_repeated_key_holds(self):
        # json.loads keeps the last of two equal keys: a refutation followed by a survival would pass the draft.
        refuted_then_survives = '[{"draft": 1, "verdict": "refuted", "grounds": "duplicate", "verdict": "survives", "reason": "Fine."}]'
        survives_then_refuted = '[{"draft": 1, "verdict": "survives", "reason": "Fine.", "verdict": "refuted", "grounds": "duplicate"}]'
        for content in (refuted_then_survives, "```json\n" + survives_then_refuted + "\n```",
                        '[{"draft": 1, "draft": 2, "verdict": "survives", "reason": "Fine."}, {"draft": 2, "verdict": "survives", "reason": "Ok."}]'):
            self.assertIn("named a field twice", self.asked_once(completion(content), ("Add X", "Add Y") if '"draft": 2' in content else ("Add X",)))

    def test_one_bare_or_one_fenced_list_is_read(self):
        item = {"draft": 1, "verdict": "survives", "reason": "Fine."}
        for content in (json.dumps([item]), "  " + verdicts(item) + "\n", "```\n" + json.dumps([item]) + "\n```"):
            gateway = Gateway(self, {"gpt-6.2-sol": [completion(content)]})
            out, _ = skeptic.challenge(answer_with("Add X"), call(gateway), MODELS, SOURCES)
            self.assertEqual([d["title"] for d in tickets.split_answer(out)[1]], ["Add X"], content)

    def test_two_verdict_blocks_hold(self):
        refute = verdicts({"draft": 1, "verdict": "refuted", "grounds": "wrong evidence", "reason": "The post never says it."})
        survive = verdicts({"draft": 1, "verdict": "survives", "reason": "On second thought, fine."})
        self.assertIn("more than one block", self.asked_once(completion(refute + "\n\n" + survive)))
        self.assertIn("more than one block", self.asked_once(completion(refute + "\n\n```\nnot json\n```")))

    def test_an_empty_reply_holds(self):
        for content in ("", "   ", None):
            self.assertIn("gave an empty reply", self.asked_once(completion(content)))

    def test_a_malformed_completion_holds(self):
        self.assertIn("held no chat completion", self.asked_once((200, {"id": "chatcmpl-1", "object": "chat.completion", "choices": []})))
        self.assertIn("held no chat completion", self.asked_once((200, {"id": "chatcmpl-1", "object": "chat.completion"})))
        self.assertIn("was not JSON", self.asked_once((200, b"<html>gateway</html>")))

    def test_a_completion_not_finished_by_stop_holds(self):
        good = verdicts({"draft": 1, "verdict": "survives", "reason": "Fine."})
        for finish in ("content_filter", "tool_calls", "function_call"):
            self.assertIn(f"finished by {finish}", self.asked_once(completion(good, finish=finish)), finish)
        status, body = completion(good)
        for finish in (None, "done"):
            changed = json.loads(json.dumps(body))
            changed["choices"][0]["finish_reason"] = finish
            self.assertIn("not finished by stop", self.asked_once((status, changed)), finish)
        del changed["choices"][0]["finish_reason"]
        self.assertIn("not finished by stop", self.asked_once((status, changed)))

    def test_a_cut_off_reply_holds(self):
        self.assertIn("cut off", self.asked_once(completion(verdicts({"draft": 1, "verdict": "survives", "reason": "Fi"}), finish="length")))

    def test_a_gateway_that_refuses_or_cannot_be_reached_tries_the_next_model(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [refusal(503, "overloaded")],
                                 "hive": [completion(verdicts({"draft": 1, "verdict": "survives", "reason": "Fine."}))]})
        out, said = skeptic.challenge(answer_with("Add X"), call(gateway), MODELS, SOURCES)
        self.assertEqual([d["title"] for d in tickets.split_answer(out)[1]], ["Add X"])
        self.assertEqual(gateway.models(), ["gpt-6.2-sol", "hive"])
        self.assertEqual(said, ["hive: 1 of 1 draft(s) survive"])

    def test_no_skeptic_answering_holds(self):
        gateway = Gateway(self, {"gpt-6.2-sol": [refusal(500, "boom")], "hive": [refusal(429, "slow down")]})
        out, _ = skeptic.challenge(answer_with("Add X"), call(gateway), MODELS, SOURCES)
        digest = held(self, out, 1)
        self.assertIn("HTTP 500", digest)
        self.assertIn("HTTP 429", digest)
        out, _ = skeptic.challenge(answer_with("Add X"), skeptic.gateway_call("http://127.0.0.1:9", KEY, DIRECT), MODELS[:1], SOURCES)
        self.assertIn("could not be reached", held(self, out, 1))


if __name__ == "__main__":
    unittest.main()
