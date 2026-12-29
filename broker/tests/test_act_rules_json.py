"""A business's own document in an answer (`json_text`), a review of it, a
requirement that only holds the read (`answer: {}`), and free reads whose
answers name no id (admin.py check_shape, acts.py, actrules.py;
docs/tools.md). On the stand-ins of test_act_rules.py. Nothing real is
called; every name is made up.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import mcp_fake  # noqa: E402
import test_acts  # noqa: E402
import test_admin  # noqa: E402
import test_act_rules  # noqa: E402
from test_act_rules import ARTICLE, CONTENT_MCP, ID, OTHER, FakeProduct  # noqa: E402

# The other company's `doc`: a JSON object (or null), not text.
DOC = {"type": "doc", "content": [{"type": "paragraph", "text": "Our guide says the app saves you ten hours a week — ünïcode kept."}]}
CHECK_ARTICLE = {
    "name": "check_article", "tool": "check_article", "connection": "content",
    "fields": {"id": {**ID, "required": True}},
    "answer": {"keys": ["version", "instant", "final", "ready"]},
    "result": {},
    "cost": {"per_call": 0},
}
LIST_REVISIONS = {
    "name": "list_revisions", "tool": "list_revisions", "connection": "content",
    "fields": {"id": {**ID, "required": True}},
    "answer": {"keys": ["revisions", "version", "at"], "max_items": 50},
    "result": {},
    "cost": {"per_call": 0},
}


def config(doc_max=2000, **changes) -> dict:
    data = test_act_rules.config(**changes)
    acts = data["businesses"]["example"]["acts"]
    get = next(a for a in acts if a["name"] == "get_article")
    get["answer"]["types"]["doc"] = {"type": "json_text", "max": doc_max}
    acts += [copy.deepcopy(CHECK_ARTICLE), copy.deepcopy(LIST_REVISIONS)]
    return data


class FakeContent(FakeProduct):
    """test_act_rules's product, with documents as JSON objects and two
    reads that answer with no id."""

    def __init__(self):
        super().__init__()
        for article in self.articles.values():
            article["doc"] = copy.deepcopy(DOC)

    def __call__(self, method, url, headers, body, timeout):
        sent = json.loads(body) if body and not url.startswith(test_act_rules.GATEWAY) else {}
        if url == CONTENT_MCP and sent.get("method") == "tools/call" and sent["params"]["name"] in ("check_article", "list_revisions"):
            tool, arguments = sent["params"]["name"], sent["params"]["arguments"]
            self.content_calls.append((tool, arguments))
            article = self.articles[arguments["id"]]
            if tool == "check_article":
                answer = {"version": article["version"], "instant": "2027-01-15T18:00:00Z", "final": False, "ready": article["ready"]}
            else:
                answer = {"revisions": [{"version": n, "at": "2027-01-1%dT10:00:00Z" % n} for n in range(1, article["version"] + 1)]}
            return self.reply(sent["id"], {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer)}]})
        return super().__call__(method, url, headers, body, timeout)


def shape(types: dict, keys=()) -> admin.AdminQuery:
    return admin.AdminQuery("q", "t", {}, frozenset(keys), {}, 50, admin._types(types, "t", admin.MAX_TEXT_CHARS))


class JsonText(unittest.TestCase):
    def test_any_json_becomes_its_compact_text_unchecked_inside(self):
        query = shape({"doc": {"type": "json_text", "max": 500}, "path": {"type": "json_text", "max": 500}}, ["problems"])
        data = {"doc": {"anything": ["a person's name", {"deep": None}], "ünï": 1.5}, "problems": [{"path": ["sections", 2, "body"]}]}
        self.assertEqual(admin.check_shape(data, query), "")
        self.assertEqual(data["doc"], '{"anything":["a person\'s name",{"deep":null}],"ünï":1.5}')
        self.assertEqual(data["problems"][0]["path"], '["sections",2,"body"]', "a list of strings and numbers")
        for value, text in (("plain words", '"plain words"'), (3, "3"), (True, "true"), ([], "[]")):
            data = {"doc": value}
            self.assertEqual(admin.check_shape(data, query), "")
            self.assertEqual(data["doc"], text)
        data = {"doc": None}
        self.assertEqual((admin.check_shape(data, query), data["doc"]), ("", None))
        self.assertEqual(json.loads(json.dumps({"doc": "line\nbreak\ttab"}))["doc"], "line\nbreak\ttab")
        data = {"doc": "line\nbreak\x01"}
        self.assertEqual(admin.check_shape(data, query), "", "JSON escapes control characters")
        self.assertEqual(data["doc"], '"line\\nbreak\\u0001"')
        self.assertIn("not plain text", admin.check_shape({"doc": "del\x7f"}, query))

    def test_a_document_longer_than_its_max_becomes_null_and_its_path_is_named(self):
        query = shape({"doc": {"type": "json_text", "max": 20}}, ["article"])
        too_long = []
        data = {"article": {"doc": {"text": "x" * 30}}}
        self.assertEqual(admin.check_shape(data, query, too_long=too_long), "", "never a refusal")
        self.assertEqual((data["article"]["doc"], too_long), (None, ["$.article.doc"]), "never cut")
        data = {"article": {"doc": {"text": "x" * 8}}}
        self.assertEqual(admin.check_shape(data, query), "")
        self.assertEqual(data["article"]["doc"], '{"text":"xxxxxxxx"}', "20 characters, the most")

    def test_its_max_is_required_and_capped_and_it_is_never_a_page_source(self):
        self.assertEqual(admin._types({"d": {"type": "json_text", "max": 200000}}, "t")["d"]["max"], 200000)
        for bad in ({"type": "json_text"}, {"type": "json_text", "max": 200001}, {"type": "json_text", "max": 0}):
            with self.assertRaises(admin.AdminConfigError):
                admin._types({"d": bad}, "t")
        types = admin._types({"d": {"type": "json_text", "max": 100}}, "t")
        with self.assertRaises(admin.AdminConfigError) as caught:
            admin._page({"min_group": 3, "counts": ["n"]}, {}, types, "p")
        self.assertIn("json_text", str(caught.exception))


class Rules(test_act_rules.Rules):
    def setUp(self):
        super().setUp()
        self.studio = FakeContent()
        self.desk = self.make(config())

    def test_a_read_s_json_document_reaches_the_review_as_its_text(self):
        self.read()
        review = self.one("claims_review", {"id": ARTICLE}, "cr1")
        self.assertEqual((review["result"], review["made"]["status"]), ("made", "passed"), review)
        ((_url, _headers, body),) = self.studio.gateway_calls
        self.assertEqual(body["messages"][1]["content"], json.dumps(DOC, ensure_ascii=False, separators=(",", ":")))
        self.assertEqual(self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr1")["result"], "made")

    def test_a_document_too_long_to_review_does_not_pass_and_is_never_sent_in_part(self):
        self.restart(config(doc_max=40))
        self.read()
        review = self.one("claims_review", {"id": ARTICLE}, "cr1")
        self.assertEqual((review["result"], review["why"], review["made"]["status"]), ("made", "too_long", "not_passed"))
        self.assertEqual(review["review"]["problems"], [{"claim": "", "why": "too long to review"}])
        self.assertEqual(self.studio.gateway_calls, [], "nothing sent")
        refused = self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr1")
        self.assertEqual(refused["why"], "requires:claims_review")

    def test_a_missing_or_empty_document_is_no_document(self):
        for n, doc in enumerate((None, {}, [], "")):
            self.studio.articles[ARTICLE]["doc"] = doc
            failed = self.one("claims_review", {"id": ARTICLE}, f"cr{n}")
            self.assertEqual((failed["result"], failed["why"]), ("failed", "review:no_document"), doc)
        self.assertEqual(self.studio.gateway_calls, [])

    def test_a_review_s_read_may_be_json_text_or_own_text_and_nothing_else(self):
        data = config()
        get = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "get_article")
        get["answer"]["types"]["doc"] = {"type": "id"}
        with self.assertRaises(admin.AdminConfigError) as caught:
            admin.parse_admin_config(json.dumps(data), {"example"})
        self.assertIn("own_text or json_text", str(caught.exception))

    # ---- a requirement that only holds the read, for a cap
    def test_an_empty_answer_only_requires_the_read_and_holds_its_section_for_a_cap(self):
        data = config(caps=[{"name": "per_week", "acts": ["publish"], "period": "week", "by": "requires:section",
                             "counts": {"guides": 1, "blog": 1}}])
        publish = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "publish")
        publish["requires"] = {"act": "get_article", "same": "id", "as": "id", "answer": {}}
        self.restart(data)
        self.assertEqual(self.publish()["why"], "requires:get_article", "still read first")
        self.studio.articles[ARTICLE]["ready"] = False
        self.read()
        self.assertEqual(self.publish()["result"], "made", "nothing required of the answer")
        self.now += 86400
        self.read(key="r2")
        self.assertEqual(self.publish(key="p2")["why"], "over_cap:per_week", "counted by the section that read held")
        self.read(OTHER, key="r3")
        self.assertEqual(self.publish(OTHER, key="p3")["result"], "made", "a post has its own count")
        self.assertIn('"tag":{"requires:section":"guides"}', self.ledger_text())

    # ---- reads whose answers name no id
    def test_a_free_read_with_no_id_in_its_answer_is_made_with_the_id_it_was_asked_for(self):
        check = self.one("check_article", {"id": ARTICLE}, "c1")
        self.assertEqual((check["result"], check["made"]["id"]), ("made", ARTICLE), check)
        revisions = self.one("list_revisions", {"id": ARTICLE}, "l1")
        self.assertEqual((revisions["result"], revisions["made"]["id"]), ("made", ARTICLE))
        self.assertIn(f'"made_id":"{ARTICLE}"', self.ledger_text())

    def test_a_publish_may_require_such_a_read(self):
        data = config(caps=[])                     # the caps count by get_article's section
        publish = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "publish")
        publish["requires"] = {"act": "check_article", "same": "id", "as": "id", "answer": {"ready": True, "final": False}}
        self.restart(data)
        self.assertEqual(self.publish()["why"], "requires:check_article")
        self.studio.articles[ARTICLE]["ready"] = False
        self.assertEqual(self.one("check_article", {"id": ARTICLE}, "c1")["result"], "made")
        self.assertEqual(self.publish(key="p2")["why"], "requires:check_article")
        self.studio.articles[ARTICLE]["ready"] = True
        self.one("check_article", {"id": ARTICLE}, "c2")
        self.assertEqual(self.publish(key="p3")["result"], "made")

    def test_a_free_read_may_take_a_key_of_the_business_s_own_shape_instead_of_an_id(self):
        """The other company's lifecycle keys (`^[a-z][a-z0-9_]{2,62}$`, no prefix): a string field with a `pattern`, the read's one
        required field; a value of another shape is refused before anything is called, never counted."""
        data = config()
        check = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
        check["fields"] = {"id": {"type": "string", "max": 64, "required": True, "pattern": "^a_[A-Za-z]{16}$"}}
        self.restart(data)
        made = self.one("check_article", {"id": ARTICLE}, "k1")
        self.assertEqual((made["result"], made["made"]["id"]), ("made", ARTICLE), made)
        calls = len(self.studio.content_calls)
        refused = self.one("check_article", {"id": "a_" + "x" * 15 + "!"}, "k2")
        self.assertEqual(refused["result"], "refused", refused)
        self.assertIn("not of the shape the business gives it", refused["why"])
        self.assertEqual(len(self.studio.content_calls), calls, "nothing was called")
        listed = self.desk.catalog("example")
        fields = next(a for a in listed["acts"] if a["act"] == "check_article")["fields"]
        self.assertEqual(fields["id"]["pattern"], "^a_[A-Za-z]{16}$", "the catalog shows the shape as text")
        json.dumps(listed)

    def test_a_pattern_is_for_a_string_and_whole(self):
        for spec in ({"type": "id", "required": True, "pattern": "^a$"}, {"type": "string", "required": True, "pattern": "a_[a-z]+"},
                     {"type": "string", "required": True, "pattern": "^([a-z$"}):
            data = config()
            check = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
            check["fields"] = {"id": spec}
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            self.assertIn("pattern", str(caught.exception), spec)

    def test_a_read_only_free_read_by_a_patterned_key_runs_on_the_reading_client(self):
        """NORTHWIND's preview: no `connection`, `read_only: true`, free, inside, one required string key with a pattern: it
        runs on the business's reading client (the base one), and the connection switches do not hold it."""
        data = config()
        acts = data["businesses"]["example"]["acts"]
        check = next(a for a in acts if a["name"] == "check_article")
        check.pop("connection")
        check.update(read_only=True, fields={"id": {"type": "string", "max": 64, "required": True, "pattern": "^a_[A-Za-z]{16}$"}})
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        act = sites["example"].acts.acts["check_article"]
        self.assertEqual(act.connection, "", "the reading client")
        listed = None
        self.restart(data)
        listed = self.desk.catalog("example")
        entry = next(a for a in listed["acts"] if a["act"] == "check_article")
        self.assertEqual((entry["connection"], entry["connection_switch"]), ("reading", "on"))
        self.assertNotIn("", listed["connection_switches"])
        # Made through the reading client: the business's own admin MCP server, with its login.
        base, reading = self.studio, test_admin.FakeAdmin()
        reading.answers["check_article"] = {"version": 3, "instant": "2027-01-15T18:00:00Z", "final": False, "ready": True}

        def product(method, url, headers, body, timeout):
            if url in (test_admin.TOKEN_URL, test_admin.MCP_URL) or mcp_fake.METADATA in url:
                return reading(method, url, headers, body, timeout)
            return base(method, url, headers, body, timeout)

        self.desk.admin.send = product
        made = self.one("check_article", {"id": ARTICLE}, "rc1")
        self.assertEqual((made["result"], made["made"]["id"]), ("made", ARTICLE), made)
        seen = [(c[1], json.loads(c[3])["params"]["arguments"]) for c in reading.calls if c[1] == test_admin.MCP_URL
                and json.loads(c[3]).get("method") == "tools/call"]
        self.assertEqual(seen, [(test_admin.MCP_URL, {"id": ARTICLE})], "on the reading client's own server")

    def test_a_read_on_the_reading_client_is_not_outward_by_its_name(self):
        """NORTHWIND's `get_lifecycle_email_preview` names an email: as a read on the reading client it loads; the same name on
        a connection's act that is not such a read still has to say it is outward."""
        data = config()
        check = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
        check.pop("connection")
        check.update(name="preview_lifecycle_email", tool="get_lifecycle_email_preview", read_only=True,
                     fields={"key": {"type": "string", "max": 63, "required": True, "pattern": "^[a-z][a-z0-9_]{2,62}$"}})
        act = admin.parse_admin_config(json.dumps(data), {"example"})["example"].acts.acts["preview_lifecycle_email"]
        self.assertEqual((act.connection, act.outward), ("", False))
        data = config()
        check = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
        check.update(name="preview_lifecycle_email", tool="get_lifecycle_email_preview")
        with self.assertRaises(admin.AdminConfigError) as caught:
            admin.parse_admin_config(json.dumps(data), {"example"})
        self.assertIn("looks like it goes outward", str(caught.exception))

    def test_the_lab_s_northwind_email_entries_load(self):
        """The entries the pins builder loads (the query and the preview act, as prepared for NORTHWIND): both parse."""
        path = "/srv/build/events-bus/northwind-email/admin-entries.json"
        if not os.path.exists(path):
            self.skipTest("the prepared entries are on the builder's machine only")
        with open(path, encoding="utf-8") as handle:
            entries = json.load(handle)
        data = config()
        site = data["businesses"]["example"]
        site["queries"] = site.get("queries", []) + [entries["query"]]
        act = dict(entries["act"])
        site["acts"].append(act)
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        made = sites["example"].acts.acts["preview_lifecycle_email"]
        self.assertEqual((made.connection, made.free, made.outward), ("", True, False))
        self.assertIn("lifecycle_messages", [q.name for q in sites["example"].queries])

    def test_the_reading_client_takes_only_such_a_read(self):
        def refused(change, words="reading client"):
            data = config()
            check = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
            check.pop("connection")
            check.update(read_only=True, fields={"id": {"type": "string", "max": 64, "required": True, "pattern": "^a_[A-Za-z]{16}$"}})
            change(check)
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            self.assertIn(words, str(caught.exception))

        refused(lambda a: a.update(read_only=False), "connections")                                    # not marked read-only
        refused(lambda a: a.update(cost={"per_call": 1}))                                              # not free
        refused(lambda a: a.update(outward=True))                                                      # outward
        refused(lambda a: a.update(fields={"id": {"type": "string", "max": 64, "required": True}}))    # no pattern
        refused(lambda a: a.update(fields={"id": {**ID, "required": True}}))                           # an id, not a patterned key
        refused(lambda a: a["fields"].update(other={"type": "string", "max": 9, "required": True, "pattern": "^x$"}))  # two keys
        refused(lambda a: a.update(read_only="yes"), "read_only")

    def test_only_a_free_inside_read_of_one_id_may_leave_result_id_out(self):
        def bad(change):
            data = config()
            act = next(a for a in data["businesses"]["example"]["acts"] if a["name"] == "check_article")
            change(act)
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            self.assertIn("result.id", str(caught.exception))

        bad(lambda a: a.update(cost={"per_call": 1}))                                       # paid
        bad(lambda a: a.update(outward=True))                                               # outward
        bad(lambda a: a["fields"].update(other={"type": "id", "required": True}))           # two ids
        bad(lambda a: a.update(fields={"id": {"type": "string", "required": True}}))        # not an id
        data = copy.deepcopy(test_acts.config())
        del data["businesses"]["example"]["acts"][0]["result"]["id"]                        # make_video: paid, from its answer
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(data), {"example"})


# test_act_rules.py runs its own tests; this class borrows its set-up only.
for _name in dir(test_act_rules.Rules):
    if _name.startswith("test") and _name not in Rules.__dict__:
        setattr(Rules, _name, None)


if __name__ == "__main__":
    unittest.main()
