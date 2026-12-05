"""Acts, three additions (acts.py, admin.py; docs/tools.md):

  * an act's `string` field may declare a `max` up to 32,000 characters (a
    whole draft's text), and every route such a value takes holds it;
  * a product's own error code (an MCP `isError` answer's `error`) is carried
    into the reason, `tool_error:<code>`, for acts, reads and proposals, and
    an MCP act's `no_charge_errors` releases the hold for the codes it lists;
  * `result` names a field of the answer or a dotted path into it (`asset.id`).

Nothing real is called; every name is made up.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import broker  # noqa: E402
import test_acts  # noqa: E402
import test_admin  # noqa: E402
from test_acts import PROMPT, STUDIO_MCP, FakeStudio, config  # noqa: E402

# A content product's draft: its whole text in one `string` field (the other company's
# `doc`, a JSON string of an article), up to 32,000 characters.
DRAFT_ARTICLE = {
    "name": "draft_article", "tool": "create_draft", "connection": "studio",
    "fields": {"title": {"type": "string", "max": 110, "required": True}, "doc": {"type": "string", "max": 32000}},
    "answer": {"keys": ["version", "next"], "dimensions": {"state": ["draft"]}, "types": {"id": {"type": "id", "prefix": "a_"}}},
    "result": {"id": "id", "status": "state"},
    "cost": {"per_call": 0},
    "no_charge_errors": ["rate_limited", "invalid", "forbidden_for_service"],
}
# A studio act whose answer holds the made thing under `asset` (BROMI: the other company's
# studio answers `{asset: {id, url, state}, credits_used}`).
STUDIO_IMAGE = {
    "name": "studio_image", "tool": "studio_generate", "connection": "studio",
    "fields": {"prompt": {"type": "string", "max": 300, "required": True}},
    "answer": {"keys": ["asset", "credits_used"], "dimensions": {"state": ["queued", "ready"]},
               "types": {"id": {"type": "id", "prefix": "ast_"}, "url": {"type": "url", "hosts": ["studio.example"]}}},
    "result": {"id": "asset.id", "link": "asset.url", "status": "asset.state"},
    "cost": {"from_answer": "credits_used", "reserve": 10},
}


def setUpModule():
    test_acts.setUpModule()


def article(characters: int) -> str:
    """A draft's JSON text of exactly this many characters, quotes and all
    (each `"` is two characters once it is JSON in a request)."""
    block = json.dumps({"type": "p", "text": "Pick the preset, then render."}, separators=(",", ":"))
    head, tail = '{"title":"How to","steps":[{"id":"one","blocks":[', ']}]}'
    blocks = ",".join([block] * ((characters - len(head) - len(tail)) // (len(block) + 1)))
    text = head + blocks + tail
    text = text[:-len(tail) - 2] + " " * (characters - len(text)) + text[-len(tail) - 2:]
    assert len(text) == characters
    return text


def codes_config(**changes):
    data = config(**changes)
    data["businesses"]["example"]["acts"] += [copy.deepcopy(DRAFT_ARTICLE), copy.deepcopy(STUDIO_IMAGE)]
    return data


class Studio(FakeStudio):
    """The stand-in product, with a draft tool and a studio tool. `refuse`:
    the next tool call answers `isError: true` with this structuredContent
    (or, with `text_only`, as its one text content)."""

    def __init__(self):
        super().__init__()
        self.refuse, self.text_only = None, False

    def __call__(self, method, url, headers, body, timeout):
        sent = json.loads(body) if body else {}
        if url == STUDIO_MCP and sent.get("method") == "tools/call":
            tool = sent["params"]["name"]
            if self.refuse is not None:
                self.calls.append((url, dict(headers), body))
                answer = self.refuse
                result = {"content": [{"type": "text", "text": json.dumps(answer)}], "isError": True}
                if not self.text_only:
                    result["structuredContent"] = answer
                return self.reply(sent["id"], result)
            if tool == "create_draft":
                self.calls.append((url, dict(headers), body))
                answer = {"id": "a_Q7x2k9", "state": "draft", "version": 1, "next": 1}
                return self.reply(sent["id"], {"structuredContent": answer, "content": []})
            if tool == "studio_generate":
                self.calls.append((url, dict(headers), body))
                answer = {"asset": {"id": "ast_8f3kq2", "url": "https://studio.example/a/ast_8f3kq2", "state": "ready"}, "credits_used": 6}
                return self.reply(sent["id"], {"structuredContent": answer, "content": []})
        return super().__call__(method, url, headers, body, timeout)


class Ceiling(unittest.TestCase):
    """A declared maximum per act field, up to 32,000 characters."""

    def parse(self, data):
        return admin.parse_admin_config(json.dumps(data), {"example"})["example"]

    def test_an_act_string_field_may_declare_up_to_32000(self):
        site = self.parse(codes_config())
        self.assertEqual(site.acts.acts["draft_article"].fields.fields["doc"]["max"], 32000)
        self.assertEqual(admin.MAX_TEXT_CHARS, 32000)

    def test_past_the_ceiling_or_on_another_type_or_a_proposal_it_is_refused(self):
        def bad(edit):
            data = codes_config()
            edit(data["businesses"]["example"])
            with self.assertRaises(admin.AdminConfigError) as caught:
                self.parse(data)
            return str(caught.exception)

        self.assertIn("1 to 32000", bad(lambda e: e["acts"][4]["fields"]["doc"].update(max=32001)))
        bad(lambda e: e["acts"][0]["fields"]["seconds"].update(max=2001))                       # an integer act field: 2,000 still
        bad(lambda e: e["acts"][4]["fields"].update(tags={"type": "string_list", "max": 2001}))  # each text of a list: 2,000 still
        bad(lambda e: e["propose"]["fields"]["reply"].update(max=2001))                          # a proposal's field: 2,000 still

    def test_a_32000_character_value_passes_and_one_more_is_refused_by_its_field_name(self):
        spec = self.parse(codes_config()).acts.acts["draft_article"].fields
        self.assertEqual(admin.check_arguments({"title": "How to", "doc": article(32000)}, spec), "")
        why = admin.check_arguments({"title": "How to", "doc": article(32001)}, spec)
        self.assertEqual(why, "doc: not plain text of at most 32000 characters")

    def test_the_routes_take_such_a_value_in_its_json_escaping(self):
        # Each character escaped at its longest (a character outside the
        # Basic Multilingual Plane is two \\uXXXX, twelve bytes) still fits.
        worst = json.dumps({"items": [{"key": "schedule/a/1/1", "act": "draft_article",
                                       "arguments": {"title": "x" * 110, "doc": "\U0001F600" * 32000}}]}).encode()
        self.assertLessEqual(len(worst), broker.MAX_ADMIN_ACT_BYTES)
        one = json.dumps({"key": "k", "act": "draft_article", "arguments": {"title": "x" * 110, "doc": "\U0001F600" * 32000}}).encode()
        self.assertLessEqual(len(one), broker.MAX_SESSION_ACT_BYTES)
        port = broker.SessionPort.__new__(broker.SessionPort)
        self.assertEqual(port.body_limit("POST", "/v1/session/act"), broker.MAX_SESSION_ACT_BYTES)
        self.assertEqual(port.body_limit("POST", "/v1/session/report"), broker.MAX_SESSION_BODY_BYTES, "every other route as it was")


class Codes(test_acts.Desk):
    """A product's own error code: carried, logged, and, when the act lists
    it in `no_charge_errors`, nothing counted."""

    def setUp(self):
        super().setUp()
        self.studio = Studio()
        self.desk = self.make(codes_config())

    def draft(self, key="schedule/trend-watch/101/1"):
        return self.act("draft_article", key=key, title="How to", doc=article(32000))

    def video(self, key="schedule/trend-watch/101/2"):
        return self.act("make_video", key=key, prompt=PROMPT)

    def test_a_listed_code_releases_the_hold_and_counts_nothing(self):
        # The other company's refusal: {error: "refused", ...detail, message}; the
        # detail's own `error` comes after the spread, so it is the one that stands.
        self.studio.refuse = {**{"error": "refused"}, **{"error": "rate_limited", "retry_after": 60}, "message": "Slow down, Jane."}
        data = codes_config()
        data["businesses"]["example"]["acts"][4]["cost"] = {"per_call": 2}
        self.desk = self.make(data)
        result = self.draft()
        self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "tool_error:rate_limited", 0), result)
        self.assertEqual(self.total()["spent"], 0, "nothing counted")
        self.assertEqual(self.total()["acts"], 0)
        self.assertIn('"result":"released"', self.ledger_text())
        self.assertNotIn("Jane", json.dumps(result) + self.ledger_text(), "never the product's message")
        self.assertIsNone(self.desk.ledger.earlier("schedule/trend-watch/101/1"), "the key may be sent again")

    def test_an_unlisted_code_is_counted_with_its_code_in_the_reason(self):
        self.studio.refuse = {"error": "not_found", "message": "No such thing."}
        result = self.video()
        self.assertEqual((result["result"], result["why"]), ("failed", "tool_error:not_found"), result)
        self.assertEqual(result["cost"], 40, "what was held: the answer reported no cost")
        self.assertEqual(self.total()["spent"], 40)

    def test_no_code_is_counted_as_before(self):
        for number, refusal in enumerate(({"error": "Something went wrong on the console. Try again."}, {"message": "no code"}, {}), 2):
            data = codes_config()
            data["businesses"]["example"]["acts"][4]["cost"] = {"per_call": 2}
            self.desk = self.make(data)
            self.studio.refuse = refusal
            result = self.draft(key=f"schedule/trend-watch/101/{number}")
            self.assertEqual((result["result"], result["why"], result["cost"]), ("failed", "tool_error", 2), (refusal, result))
        self.assertEqual(self.total()["spent"], 6)

    def test_a_code_of_the_wrong_shape_is_only_tool_error_and_counted(self):
        for number, code in enumerate(("Rate-Limited", "rate limited", "x" * 65, "a1", 429, ["rate_limited"]), 2):
            self.studio.refuse = {"error": code}
            result = self.draft(key=f"schedule/trend-watch/101/{number}")
            self.assertEqual((result["result"], result["why"]), ("failed", "tool_error"), (code, result))
        self.assertEqual(admin.tool_error_code({"error": "x" * 64}), "x" * 64)

    def test_an_answer_cannot_set_the_code_itself(self):
        self.studio.refuse = {"error": "Something went wrong.", "__tool_code__": "rate_limited"}
        data = codes_config()
        data["businesses"]["example"]["acts"][4]["cost"] = {"per_call": 2}
        self.desk = self.make(data)
        result = self.draft()
        self.assertEqual((result["result"], result["why"], result["cost"]), ("failed", "tool_error", 2))

    def test_an_http_act_s_error_answer_cannot_set_a_code(self):
        real = self.studio.__class__.__call__

        def refused(method, url, headers, body, timeout):
            if url == test_acts.STUDIO_API + "/v1/gen/image":
                self.studio.calls.append((url, dict(headers), body))
                return 400, {}, json.dumps({"error": "rate_limited", "__tool_code__": "rate_limited"}).encode()
            return real(self.studio, method, url, headers, body, timeout)
        self.desk.admin.send = refused
        result = self.act("make_image", key="schedule/trend-watch/101/1", prompt=PROMPT)
        self.assertEqual((result["result"], result["why"]), ("failed", "tool_error"), "an http act's codes are its statuses, as before")

    def test_the_code_is_read_from_the_text_content_too(self):
        self.studio.refuse, self.studio.text_only = {"error": "invalid", "field": "title"}, True
        result = self.draft()
        self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "tool_error:invalid", 0))

    def test_a_studio_answer_records_the_made_things_id_by_its_path(self):
        result = self.act("studio_image", prompt=PROMPT)
        self.assertEqual(result["result"], "made", result)
        self.assertEqual(result["made"], {"id": "ast_8f3kq2", "link": "https://studio.example/a/ast_8f3kq2", "status": "ready"})
        self.assertEqual(result["cost"], 6)
        self.assertIn('"made_id":"ast_8f3kq2"', self.ledger_text())

    def test_a_studio_answer_whose_path_holds_no_id_is_refused_and_counted(self):
        real = self.studio.__class__.__call__

        def wrong(method, url, headers, body, timeout):
            sent = json.loads(body) if body else {}
            if sent.get("method") == "tools/call" and sent["params"]["name"] == "studio_generate":
                self.studio.calls.append((url, dict(headers), body))
                return self.studio.reply(sent["id"], {"structuredContent": {"asset": {"state": "queued"}, "credits_used": 6}, "content": []})
            return real(self.studio, method, url, headers, body, timeout)
        self.desk.admin.send = wrong
        result = self.act("studio_image", prompt=PROMPT)
        self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "answer: no id of what was made", 6))


class Configuration(unittest.TestCase):
    def parse(self, data):
        return admin.parse_admin_config(json.dumps(data), {"example"})["example"]

    def bad(self, edit):
        data = codes_config()
        edit(data["businesses"]["example"])
        with self.assertRaises(admin.AdminConfigError) as caught:
            self.parse(data)
        return str(caught.exception)

    def test_no_charge_errors_parse_for_mcp_acts(self):
        act = self.parse(codes_config()).acts.acts["draft_article"]
        self.assertEqual(act.no_charge_errors, ("rate_limited", "invalid", "forbidden_for_service"))
        self.assertEqual(self.parse(config()).acts.acts["make_video"].no_charge_errors, (), "none unless listed")

    def test_no_charge_errors_on_an_http_act_or_a_malformed_code_is_refused(self):
        self.assertIn("via: mcp", self.bad(lambda e: e["acts"][1].update(no_charge_errors=["invalid"])))
        self.assertIn("via: mcp", self.bad(lambda e: e["acts"][1].update(no_charge_errors=[])))
        for wrong in (["Invalid"], ["rate-limited"], ["x" * 65], [""], [429], "invalid", ["a"] * 25, ["two words"]):
            self.bad(lambda e, w=wrong: e["acts"][4].update(no_charge_errors=w))

    def test_result_paths_are_held_to_the_answer(self):
        site = self.parse(codes_config())
        self.assertEqual(site.acts.acts["studio_image"].result, {"id": "asset.id", "link": "asset.url", "status": "asset.state"})
        self.bad(lambda e: e["acts"][5]["result"].update(id="made.id"))                 # `made` is not in keys or types
        self.bad(lambda e: e["acts"][5]["result"].update(id="asset.url"))               # a url, not an id
        self.bad(lambda e: e["acts"][5]["result"].update(link="asset.id"))              # an id, not a url
        self.bad(lambda e: e["acts"][5]["result"].update(status="asset.credits_used"))  # not a dimension
        self.bad(lambda e: e["acts"][5]["result"].update(id="asset..id"))
        self.bad(lambda e: e["acts"][5]["result"].update(id="a.b.c.d.id"))             # deeper than four parts
        self.bad(lambda e: e["acts"][5]["result"].update(id=7))

    def test_every_example_still_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "admin.example.json"), encoding="utf-8") as handle:
            admin.parse_admin_config(handle.read(), {"example"})
        self.parse(config())


class ReadsAndProposals(test_admin.Admin):
    """A read's and a proposal's tool error carry the product's code."""

    def test_a_read_carries_the_code_and_the_log_says_it(self):
        real = self.fake.reply

        def refuse(number, result, extra=None):
            if "structuredContent" in result and "total" in json.dumps(result):
                result = {"content": [{"type": "text", "text": "{}"}], "structuredContent": {"error": "forbidden_for_service", "message": "Jane may not."},
                          "isError": True}
            return real(number, result, extra)
        self.fake.reply = refuse
        status, answer = self.answer()
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["comment_trends"], {"status": "failed", "why": "tool_error:forbidden_for_service"})
        line = next(l for l in reversed(self.lines) if l.get("event") == "admin_read")
        self.assertEqual(line["queries"]["comment_trends"]["why"], "tool_error:forbidden_for_service")
        self.assertNotIn("Jane", json.dumps(self.lines))

    def test_a_read_without_a_code_is_plain_tool_error(self):
        real = self.fake.reply

        def refuse(number, result, extra=None):
            if "structuredContent" in result and "total" in json.dumps(result):
                result = {"content": [{"type": "text", "text": "{}"}], "structuredContent": {"error": "Something went wrong."}, "isError": True}
            return real(number, result, extra)
        self.fake.reply = refuse
        self.assertEqual(self.answer()[1]["results"]["comment_trends"]["why"], "tool_error")

    def test_a_proposal_carries_the_code(self):
        real = self.fake.reply

        def refuse(number, result, extra=None):
            if "saved" in json.dumps(result):
                result = {"content": [{"type": "text", "text": json.dumps({"error": "invalid", "field": "trigger", "message": "no"})}], "isError": True}
            return real(number, result, extra)
        self.fake.reply = refuse
        self.now += 1
        token = test_admin.sign(test_admin.tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        body = json.dumps({"items": [{"key": "schedule/trend-watch/101/1", "arguments": {"trigger": "price", "reply": "See the link."}}]}).encode()
        status, answer = self.broker.handle("POST", "/v1/admin/propose", {"authorization": f"Bearer {token}"}, "192.0.2.70", body)
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["why"]), ("failed", "tool_error:invalid"))
        line = next(l for l in reversed(self.lines) if l.get("event") == "admin_propose")
        self.assertEqual(line["tool_errors"], ["tool_error:invalid"])


class Routes(test_acts.Routes):
    """The tick's route takes a 32,000-character field, and says the code."""

    def setUp(self):
        super().setUp()
        studio = Studio()
        reads = test_admin.FakeAdmin()

        def send(method, url, headers, body, timeout):
            return (reads if url in (test_admin.TOKEN_URL, test_admin.MCP_URL) else studio)(method, url, headers, body, timeout)
        self.studio = studio
        self.broker.admin.send = send
        self.broker.admin.sites = admin.parse_admin_config(json.dumps(codes_config()), {"example", "empty"})

    def test_a_32000_character_draft_goes_through_the_ticks_route(self):
        status, answer = self.post("/v1/admin/act", {"items": [{"key": "schedule/trend-watch/101/1", "act": "draft_article",
                                                                 "arguments": {"title": "How to", "doc": article(32000)}}]})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["made"]["id"]), ("made", "a_Q7x2k9"))
        self.assertGreater(len(json.dumps({"doc": article(32000)})), 32768, "more than the route took before")

    def test_the_tick_hears_the_code_and_the_log_keeps_it(self):
        self.studio.refuse = {"error": "rate_limited", "message": "Slow down."}
        status, answer = self.post("/v1/admin/act", {"items": [{"key": "schedule/trend-watch/101/1", "act": "draft_article",
                                                                 "arguments": {"title": "How to"}}]})
        self.assertEqual(status, 200)
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["why"]), ("refused", "tool_error:rate_limited"))
        line = [line for line in self.lines if line.get("event") == "admin_act"][-1]
        self.assertEqual(line["tool_errors"], ["draft_article:tool_error:rate_limited"])


class GhostRoute(test_acts.GhostRoute):
    def setUp(self):
        super().setUp()
        self.studio = Studio()
        self.broker.acts.admin.send = self.studio
        self.broker.acts.admin.sites = admin.parse_admin_config(json.dumps(codes_config()), {"example"})

    def test_a_ghost_s_32000_character_draft_and_a_refusal_with_its_code(self):
        grant = self.act_grant()
        status, answer = self.call("POST", "/v1/session/act", grant, {"key": "draft-one", "act": "draft_article",
                                                                     "arguments": {"title": "How to", "doc": article(32000)}})
        self.assertEqual((status, answer.get("result")), (200, "made"), self.lines[-1])
        self.studio.refuse = {"error": "not_found"}
        status, answer = self.call("POST", "/v1/session/act", grant, {"key": "draft-two", "act": "draft_article", "arguments": {"title": "How to"}})
        self.assertEqual((status, answer["result"], answer["why"]), (200, "failed", "tool_error:not_found"))
        line = [line for line in self.lines if line.get("route") == "act"][-1]
        self.assertEqual(line["reason"], "tool_error:not_found", "the log keeps the product's code")


def _own_tests_only(*classes):
    """These classes borrow their parents' set-up; the parents' own tests
    run in their own modules, not again here."""
    for cls in classes:
        for name in dir(cls):
            if name.startswith("test") and not any(name in klass.__dict__ for klass in cls.__mro__ if klass.__module__ == __name__):
                setattr(cls, name, None)


_own_tests_only(Codes, ReadsAndProposals, Routes, GhostRoute)


if __name__ == "__main__":
    unittest.main()
