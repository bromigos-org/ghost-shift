"""Act rules beyond the money (actrules.py, acts.py; docs/tools.md): `time`,
`min` and `base64` fields, `outward_connections`, `requires` (with `fresh`),
`caps` (with `by` and `when`), the broker's own review (`via: review`) and a
carried file (`via: carry`). A stand-in product (a studio that makes videos
and answers a job's status; a content system that reads, publishes and takes
files) and a stand-in model gateway. Nothing real is called; every name is
made up.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import broker  # noqa: E402
import test_acts  # noqa: E402
from test_acts import STUDIO_MCP, ZONE, FakeStudio  # noqa: E402

CONTENT_MCP = "https://content.example/mcp"
CONTENT_TOKEN = "content-token-" + "q" * 30
GATEWAY = "http://litellm.litellm.svc.cluster.local:4000"
REVIEW_KEY = "sk-review-" + "r" * 30
ARTICLE = "a_" + "AbCdEfGhIjKlMnOp"
OTHER = "a_" + "ZyXwVuTsRqPoNmLk"
BUCKET = "acme-studio-media"
SIGNED = (f"https://storage.googleapis.com/{BUCKET}/jobs/9001/clip.mp4?X-Goog-Algorithm=GOOG4-RSA-SHA256"
          "&X-Goog-Credential=svc%40proj.iam.gserviceaccount.com%2F20270115%2Fauto%2Fstorage%2Fgoog4_request&X-Goog-Date=20270115T180000Z"
          "&X-Goog-Expires=900&X-Goog-SignedHeaders=host&X-Goog-Signature=0f1e2d3c4b5a69788796a5b4c3d2e1f0secretsignature")
SECRET_PARTS = ("secretsignature", "jobs/9001/clip.mp4", "X-Goog-Credential", "svc%40proj")
DOC = "Our guide says the app saves you ten hours a week."

ID = {"type": "id", "prefix": "a_", "length": 16}
GET_ARTICLE = {
    "name": "get_article", "tool": "get_article", "connection": "content",
    "fields": {"id": {**ID, "required": True}},
    "answer": {"keys": ["version", "ready"], "dimensions": {"section": ["guides", "blog", "news"], "state": ["draft", "approved", "published"]},
               "types": {"id": ID, "doc": {"type": "own_text", "max": 32000}}},
    "result": {"id": "id", "status": "state"},
    "cost": {"per_call": 0},
}
PUBLISH = {
    "name": "publish", "tool": "publish_article", "connection": "content", "outward": True,
    "fields": {"id": {**ID, "required": True}, "at": {"type": "time", "min_ahead_hours": 12, "max_ahead_days": 60, "required": True}},
    "answer": {"dimensions": {"state": ["scheduled"]}, "types": {"id": ID}},
    "result": {"id": "id", "status": "state"},
    "cost": {"per_call": 0},
    "requires": {"act": "get_article", "same": "id", "as": "id", "answer": {"ready": True}},
}
REVIEW = {
    "name": "claims_review", "via": "review", "connection": "content",
    "fields": {"id": {**ID, "required": True}},
    "read": {"act": "get_article", "doc": "doc", "version": "version"},
    "model": {"url": GATEWAY, "key_file": "review_key", "model": "claude-review", "family": "anthropic"},
    "prompt": "Check every factual claim in this article. List each claim that is not supported.",
}
PUBLISH_REVIEWED = {
    "name": "publish_reviewed", "tool": "publish_article", "connection": "content", "outward": True,
    "fields": {"id": {**ID, "required": True}, "at": {"type": "time", "min_ahead_hours": 12, "required": True}},
    "answer": {"dimensions": {"state": ["scheduled"]}, "types": {"id": ID}},
    "result": {"id": "id", "status": "state"},
    "cost": {"per_call": 0},
    "requires": [{"act": "get_article", "same": "id", "as": "id", "answer": {"ready": True}},
                 {"act": "claims_review", "same": "id", "as": "id", "answer": {"passed": True}, "fresh": {"act": "get_article", "field": "version"}}],
}
ATTACH = {
    "name": "attach_file", "tool": "attach_file", "connection": "content",
    "fields": {"id": {**ID, "required": True}, "file": {"type": "base64", "max_bytes": 12, "values": ["image/png", "image/webp"], "required": True},
               "raw": {"type": "base64", "max_bytes": 6}, "title": {"type": "string", "min": 5, "max": 60}},
    "answer": {"types": {"media_id": {"type": "id", "prefix": "med_"}}},
    "result": {"id": "media_id"},
    "cost": {"per_call": 0},
}
JOB_STATUS = {
    "name": "job_status", "tool": "job_status", "connection": "studio",
    "fields": {"job_id": {"type": "id", "required": True}},
    "answer": {"keys": ["asset"], "dimensions": {"state": ["queued", "done"]}, "types": {"job_id": {"type": "id"}, "signed_url": {"type": "drop"}}},
    "result": {"id": "job_id", "status": "state"},
    "cost": {"per_call": 0},
}
CARRY = {
    "name": "upload_media_from_job", "via": "carry", "connection": "content", "outward": True,
    "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com", "bucket": BUCKET,
             "made_by": ["make_video"], "ready": ["done"]},
    "to": {"tool": "upload_media", "field": "url", "pass": ["fileName", "contentType"]},
    "fields": {"job_id": {"type": "id", "required": True}, "fileName": {"type": "string", "max": 120},
               "contentType": {"type": "string", "values": ["image/jpeg", "image/png", "image/webp", "video/mp4"]}},
    "answer": {"types": {"media_id": {"type": "id", "prefix": "med_"}}},
    "result": {"id": "media_id"},
    "cost": {"per_call": 0},
    "no_charge_errors": ["not_ready", "invalid"],
}
CAPS = [{"name": "publish_per_day", "acts": ["publish"], "period": "day", "count": 1},
        {"name": "new_per_week", "acts": ["publish"], "period": "week", "by": "requires:section", "counts": {"guides": 2, "blog": 3},
         "when": {"requires:state": ["draft", "approved"]}}]


def config(**changes) -> dict:
    data = test_acts.config()
    entry = data["businesses"]["example"]
    entry["connections"]["content"] = {"auth": "token", "mcp_url": CONTENT_MCP}
    entry["acts"] += [copy.deepcopy(a) for a in (GET_ARTICLE, PUBLISH, REVIEW, PUBLISH_REVIEWED, ATTACH, JOB_STATUS, CARRY)]
    entry.update({"outward_switch": "on", "outward_connections": ["content"], "caps": copy.deepcopy(CAPS), "writer_families": ["openai"]})
    entry.update(changes)
    return data


class FakeProduct(FakeStudio):
    """The studio (FakeStudio, and a job's status with its file's signed
    address), the content system and the model gateway."""

    def __init__(self):
        super().__init__()
        self.articles = {ARTICLE: {"id": ARTICLE, "section": "guides", "state": "draft", "version": 3, "ready": True, "doc": DOC},
                         OTHER: {"id": OTHER, "section": "blog", "state": "draft", "version": 1, "ready": True, "doc": DOC}}
        self.signed, self.job_state = SIGNED, "done"
        self.verdict = {"passed": True, "problems": []}
        self.gateway_raw = None
        self.gateway_calls, self.content_calls = [], []
        self.fail_reads = False

    def __call__(self, method, url, headers, body, timeout):
        if url.startswith(GATEWAY):
            self.gateway_calls.append((url, dict(headers), json.loads(body)))
            if self.gateway_raw is not None:
                return 200, {}, self.gateway_raw
            return 200, {}, json.dumps({"choices": [{"message": {"content": json.dumps(self.verdict)}}]}).encode()
        sent = json.loads(body)
        if url == CONTENT_MCP:
            assert headers["Authorization"] == f"Bearer {CONTENT_TOKEN}"
            if sent["method"] == "initialize":
                return self.reply(sent["id"], {"protocolVersion": admin.PROTOCOL_VERSION, "capabilities": {}}, {"Mcp-Session-Id": "content-1"})
            if sent["method"] == "notifications/initialized":
                return 202, {}, b""
            tool, arguments = sent["params"]["name"], sent["params"]["arguments"]
            self.content_calls.append((tool, arguments))
            if tool == "get_article":
                if self.fail_reads:
                    return 500, {}, b""
                answer = dict(self.articles[arguments["id"]])
            elif tool == "publish_article":
                answer = {"id": arguments["id"], "state": "scheduled"}
            else:
                answer = {"media_id": f"med_{len(self.content_calls)}x7q9z"}
            return self.reply(sent["id"], {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer)}]})
        if url == STUDIO_MCP and sent["method"] == "tools/call" and sent["params"]["name"] == "job_status":
            job = sent["params"]["arguments"]["job_id"]
            answer = {"job_id": job, "state": self.job_state, "asset": {"signed_url": self.signed} if self.signed else {}}
            return self.reply(sent["id"], {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer)}]})
        return super().__call__(method, url, headers, body, timeout)


class Rules(test_acts.Desk):
    def setUp(self):
        super().setUp()
        for folder, name, value in (("example@content", "token", CONTENT_TOKEN),):
            os.makedirs(os.path.join(self.creds, folder), exist_ok=True)
            with open(os.path.join(self.creds, folder, name), "w") as handle:
                handle.write(value + "\n")
        self.accounts = os.path.join(self.tmp.name, "accounts")
        os.makedirs(os.path.join(self.accounts, "example"))
        with open(os.path.join(self.accounts, "example", "review_key"), "w") as handle:
            handle.write(REVIEW_KEY + "\n")
        self.studio = FakeProduct()
        self.desk = self.make(config())

    def make(self, data, ledger=True):
        desk = super().make(data, ledger)
        desk.accounts_dir = getattr(self, "accounts", "")
        return desk

    def at(self, hours: float) -> str:
        return datetime.fromtimestamp(self.now + hours * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def one(self, name, arguments, key, who="ghost/77.1"):
        return self.desk.act("example", [{"key": key, "act": name, "arguments": arguments}], who)[0]

    def read(self, article=ARTICLE, key="r1", who="ghost/77.1"):
        result = self.one("get_article", {"id": article}, key, who)
        self.assertEqual(result["result"], "made", result)
        return result

    def publish(self, article=ARTICLE, key="p1", who="ghost/77.1", hours=13):
        return self.one("publish", {"id": article, "at": self.at(hours)}, key, who)

    # ---- time
    def test_a_time_field_needs_its_offset_and_the_lead_and_never_echoes_the_value(self):
        spec = self.desk.site("example").acts["publish"].fields
        for value, why in (("2027-01-16T10:00:00", "not a time with its offset"), ("2027-01-16", "not a time with its offset"),
                           ("tomorrow at nine", "not a time with its offset"), (1789000000, "not a time with its offset"),
                           (self.at(-1), "must be at least 12 hours ahead"), (self.at(11.9), "must be at least 12 hours ahead"),
                           (self.at(24 * 61), "must be at most 60 days ahead")):
            wrong = admin.check_arguments({"id": ARTICLE, "at": value}, spec, self.now)
            self.assertIn(why, wrong)
            self.assertNotIn(str(value), wrong, "the field, never its value")
        self.assertEqual(admin.check_arguments({"id": ARTICLE, "at": self.at(12)}, spec, self.now), "")
        local = datetime.fromtimestamp(self.now + 13 * 3600, ZoneInfo(ZONE)).isoformat()      # ...-08:00
        self.assertEqual(admin.check_arguments({"id": ARTICLE, "at": local}, spec, self.now), "")
        self.assertIn("-08:00", local)
        self.assertEqual(admin.check_arguments({"id": ARTICLE, "at": self.at(13)[:-1] + ".250+00:00"}, spec, self.now), "")
        # The desk's clock decides, not the machine's.
        self.read()
        result = self.publish(hours=11)
        self.assertEqual((result["result"], result["why"]), ("refused", "arguments: at: must be at least 12 hours ahead"))

    def test_a_time_field_with_no_lead_must_not_be_in_the_past_and_its_keys_are_strict(self):
        spec = admin._propose({"tool": "t", "fields": {"at": {"type": "time"}}}, "p", set())
        self.assertEqual(admin.check_arguments({"at": "2000-01-01T00:00:00Z"}, spec, self.now), "at: must not be in the past")
        for bad in ({"type": "time", "min_ahead_hours": 721}, {"type": "time", "min_ahead_hours": -1}, {"type": "time", "max_ahead_days": 0},
                    {"type": "time", "max_ahead_days": 366}, {"type": "time", "min_ahead_hours": 48, "max_ahead_days": 1},
                    {"type": "string", "min_ahead_hours": 1}, {"type": "time", "min_ahead_hours": True}):
            with self.assertRaises(admin.AdminConfigError):
                admin._propose({"tool": "t", "fields": {"at": bad}}, "p", set())

    # ---- min, base64
    def test_a_string_field_s_fewest_characters(self):
        spec = self.desk.site("example").acts["attach_file"].fields
        png = "data:image/png;base64,aGVsbG8="
        self.assertEqual(admin.check_arguments({"id": ARTICLE, "file": png, "title": "Hello"}, spec), "")
        self.assertEqual(admin.check_arguments({"id": ARTICLE, "file": png, "title": "Hi"}, spec), "title: not plain text of 5 to 60 characters")
        for bad in ({"type": "string", "max": 10, "min": 11}, {"type": "string", "min": 0}, {"type": "integer", "min": 1}):
            with self.assertRaises(admin.AdminConfigError):
                admin._propose({"tool": "t", "fields": {"x": bad}}, "p", set())

    def test_a_base64_field_takes_a_file_of_at_most_its_bytes_in_the_forms_allowed(self):
        spec = self.desk.site("example").acts["attach_file"].fields

        def check(**fields):
            return admin.check_arguments({"id": ARTICLE, "file": "data:image/png;base64,aGVsbG8=", **fields}, spec)

        self.assertEqual(check(), "")
        self.assertEqual(check(file="data:image/webp;base64,aGVsbG8gd29ybGQh"), "", "12 bytes, the most")
        self.assertEqual(check(raw="aGVsbG8="), "", "standard, padded")
        self.assertEqual(check(raw="aGVsbG8"), "", "base64url, unpadded")
        self.assertEqual(check(raw="-_-_"), "", "base64url's own characters")
        self.assertEqual(check(raw="data:application/pdf;base64,aGk="), "", "no `values`: any type in the prefix")
        for field, value in (("file", "data:image/webp;base64,aGVsbG8gd29ybGQhIQ=="),   # 13 bytes
                             ("file", "data:image/gif;base64,aGVsbG8="),                 # a type not listed
                             ("file", "aGVsbG8="),                                       # `values`: the prefix is required
                             ("raw", "aGVs bG8="), ("raw", "aGVs\nbG8="),                # whitespace
                             ("raw", "aGVsbG8gd29ybGQ="),                                # 11 bytes > 6
                             ("raw", "ab+_"), ("raw", "a"), ("raw", "aGVsbG8=="), ("raw", ""), ("raw", 12), ("raw", "aGk=x")):
            wrong = check(**{field: value})
            self.assertTrue(wrong.startswith(f"{field}: not base64 of at most"), (value, wrong))
            if len(str(value)) > 4:
                self.assertNotIn(str(value), wrong)
        self.assertIn("(image/png, image/webp)", check(file="aGk="))
        for bad in ({"type": "base64"}, {"type": "base64", "max_bytes": 26214401}, {"type": "base64", "max_bytes": 0},
                    {"type": "string", "max_bytes": 5}, {"type": "base64", "max_bytes": 5, "values": ["png"]}):
            data = config()
            data["businesses"]["example"]["acts"][8]["fields"]["raw"] = bad
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})
        with self.assertRaises(admin.AdminConfigError):
            admin._propose({"tool": "t", "fields": {"f": {"type": "base64", "max_bytes": 5}}}, "p", set())   # a proposal takes no file

    def test_the_ghost_act_route_takes_a_file_s_body_only_when_a_business_has_one(self):
        self.assertEqual(broker.session_act_limit(None), broker.MAX_SESSION_ACT_BYTES)
        data = config()
        data["businesses"]["example"]["acts"][8]["fields"]["file"]["max_bytes"] = 6 * 1024 * 1024
        self.restart(data)
        limit = broker.session_act_limit(self.desk)
        self.assertGreaterEqual(limit, 4 * 2 * 1024 * 1024 + 300 * 1024, "a 6 MB file as base64 and the rest")
        self.assertLess(limit, 9 * 1024 * 1024)
        without = copy.deepcopy(test_acts.config())
        self.restart(without)
        self.assertEqual(broker.session_act_limit(self.desk), broker.MAX_SESSION_ACT_BYTES, "no file field: as it was")

    # ---- outward per connection
    def test_outward_runs_only_on_the_connections_listed(self):
        self.read()
        self.assertEqual(self.publish()["result"], "made")
        boost = self.desk.act("example", [{"key": "b1", "act": "boost_post", "arguments": {"post_id": "123"}}], "ghost/77.1")[0]
        self.assertEqual((boost["result"], boost["why"]), ("refused", "outward_off:studio"))
        catalog = self.desk.catalog("example")
        self.assertEqual(catalog["outward_connections"], ["content"])
        self.assertEqual(next(a for a in catalog["acts"] if a["act"] == "boost_post")["available"], "outward_off:studio")
        self.restart(config(outward_switch="off"))
        self.read(key="r2")
        self.assertEqual(self.publish(key="p2")["why"], "outward_off", "the business's switch first")
        data = config()
        del data["businesses"]["example"]["outward_connections"]
        self.restart(data)
        boost = self.desk.act("example", [{"key": "b2", "act": "boost_post", "arguments": {"post_id": "123"}}], "ghost/77.1")[0]
        self.assertEqual(boost["result"], "made", "without the list: the switch alone, as before")
        for wrong in (["nowhere"], "content", ["content", "content"]):
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(config(outward_connections=wrong)), {"example"})

    # ---- requires
    def test_a_publish_runs_only_after_this_run_read_the_same_article_ready(self):
        refused = self.publish()
        self.assertEqual((refused["result"], refused["why"]), ("refused", "requires:get_article"))
        self.read(OTHER, key="r-other")
        self.assertEqual(self.publish(key="p2")["why"], "requires:get_article", "another article's read")
        self.read(key="r-elsewhere", who="ghost/88.1")
        self.assertEqual(self.publish(key="p3")["why"], "requires:get_article", "another run's read")
        self.studio.articles[ARTICLE]["ready"] = False
        self.read(key="r2")
        self.assertEqual(self.publish(key="p4")["why"], "requires:get_article", "read, but not ready")
        self.studio.articles[ARTICLE]["ready"] = True
        self.read(key="r3")
        made = self.publish(key="p5")
        self.assertEqual((made["result"], made["made"]["status"]), ("made", "scheduled"))
        self.assertEqual([t for t, _a in self.studio.content_calls].count("publish_article"), 1)
        self.now += 7 * 3600
        self.assertEqual(self.publish(key="p6", hours=13)["why"], "requires:get_article", "a read hours old is forgotten")
        self.assertIn('"why":"requires"', self.ledger_text())
        self.assertEqual(next(a for a in self.desk.catalog("example")["acts"] if a["act"] == "publish")["requires"],
                         [{"act": "get_article", "answer": {"ready": True}}])

    def test_requires_keeps_a_few_plain_fields_of_a_few_ids_a_run(self):
        self.read()
        (held,) = self.desk.reads[("example", "ghost/77.1")].values()
        self.assertEqual(held[0], {"ready": True, "section": "guides", "state": "draft"}, "only what the rules use; never the document")
        for n in range(acts.REQUIRES_IDS + 5):
            self.desk._remember("example", self.desk.site("example"), self.desk.site("example").acts["get_article"], "ghost/77.1",
                                {"id": f"a_{n:016d}"}, {"ready": True})
        self.assertEqual(len(self.desk.reads[("example", "ghost/77.1")]), acts.REQUIRES_IDS)

    def test_requires_is_checked_when_the_configuration_loads(self):
        def bad(change):
            data = config()
            change(data["businesses"]["example"]["acts"][5])
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            return str(caught.exception)

        self.assertIn("reads", bad(lambda a: a["requires"].update(act="boost_post")))        # outward, another connection
        self.assertIn("reads", bad(lambda a: a["requires"].update(act="publish")))           # itself
        self.assertIn("`same`", bad(lambda a: a["requires"].update(same="at")))
        self.assertIn("`as`", bad(lambda a: a["requires"].update(**{"as": "doc"})))
        self.assertIn("answer.title", bad(lambda a: a["requires"].update(answer={"title": "x"})))
        self.assertIn("dimension", bad(lambda a: a["requires"].update(answer={"state": "gone"})))
        bad(lambda a: a["requires"].update(answer={str(n): True for n in range(9)}))      # more than 8
        bad(lambda a: a["requires"].update(answer={"ready": 1.5}))
        bad(lambda a: a["requires"].update(extra=1))
        bad(lambda a: a.update(requires=[]))
        bad(lambda a: a["requires"].update(fresh={"act": "make_video", "field": "version"}))
        bad(lambda a: a["requires"].update(fresh={"act": "get_article", "field": "title"}))

    # ---- caps
    def test_one_publish_a_day_and_two_new_guides_and_three_new_posts_a_week(self):
        self.read()
        self.assertEqual(self.publish()["result"], "made")                              # Friday: guide 1 of 2
        self.read(OTHER, key="r2")
        second = self.publish(OTHER, key="p2")
        self.assertEqual((second["result"], second["why"]), ("refused", "over_cap:publish_per_day"))
        self.assertEqual(self.studio.content_calls[-1][0], "get_article", "refused before anything was sent")
        self.now += 86400                                                              # Saturday
        self.read(key="r3")
        self.assertEqual(self.publish(key="p3")["result"], "made")                      # guide 2 of 2
        self.now += 86400                                                              # Sunday
        self.read(key="r4")
        third = self.publish(key="p4")
        self.assertEqual(third["why"], "over_cap:new_per_week", "a third new guide this week")
        self.read(OTHER, key="r5")
        self.assertEqual(self.publish(OTHER, key="p5")["result"], "made", "a blog post has its own count")
        totals = {c["name"]: c for c in self.desk.catalog("example")["caps"]}
        self.assertEqual(totals["new_per_week"]["used"], {"guides": 2, "blog": 1})
        self.assertEqual(totals["publish_per_day"]["used"], 1)
        self.now += 86400                                                              # Monday: a new week
        self.read(key="r6")
        self.assertEqual(self.publish(key="p6")["result"], "made")
        self.assertIn('"tag":{"requires:section":"guides","requires:state":"draft"}', self.ledger_text())

    def test_an_update_of_a_published_article_counts_for_the_day_and_not_the_week(self):
        self.studio.articles[ARTICLE]["state"] = "published"
        for day in range(3):
            self.read(key=f"r{day}")
            self.assertEqual(self.publish(key=f"p{day}")["result"], "made", day)
            self.now += 86400
        self.assertEqual({c["name"]: c["used"] for c in self.desk.catalog("example")["caps"]}["new_per_week"], {"guides": 0, "blog": 0})
        self.read(key="r9")
        self.assertEqual(self.publish(key="p9")["result"], "made")
        self.read(OTHER, key="r10")
        self.assertEqual(self.publish(OTHER, key="p10")["why"], "over_cap:publish_per_day", "every publish counts for the day")

    def test_counted_by_the_tag_written_when_it_was_reserved_across_a_restart(self):
        self.read()
        self.assertEqual(self.publish()["result"], "made")                              # a new guide, state draft
        self.studio.articles[ARTICLE]["state"] = "published"                            # since published
        self.restart(config())
        self.now += 86400
        self.studio.articles[ARTICLE]["state"] = "draft"
        self.read(key="r2")
        self.assertEqual(self.publish(key="p2")["result"], "made")
        self.now += 86400
        self.read(key="r3")
        self.assertEqual(self.publish(key="p3")["why"], "over_cap:new_per_week", "the first still counts, after the restart")

    def test_a_value_with_no_count_and_a_missing_value_are_refused(self):
        self.studio.articles[ARTICLE]["section"] = "news"
        self.read()
        self.assertEqual(self.publish()["why"], "over_cap:new_per_week:news")
        data = config()
        data["businesses"]["example"]["caps"][1] = {"name": "by_field", "acts": ["attach_file"], "period": "week", "by": "field:title",
                                                    "counts": {"Cover": 1}}
        self.restart(data)
        png = "data:image/png;base64,aGVsbG8="
        result = self.one("attach_file", {"id": ARTICLE, "file": png, "title": "Someone's private words"}, "f1")
        self.assertEqual(result["why"], "over_cap:by_field:unlisted", "a free text value is never named")
        result = self.one("attach_file", {"id": ARTICLE, "file": png}, "f2")
        self.assertEqual(result["why"], "over_cap:by_field:missing", "never counted as free")
        self.assertEqual(self.one("attach_file", {"id": ARTICLE, "file": png, "title": "Cover"}, "f3")["result"], "made")
        self.assertEqual(self.one("attach_file", {"id": ARTICLE, "file": png, "title": "Cover"}, "f4")["why"], "over_cap:by_field")
        self.assertNotIn("private", self.ledger_text())

    def test_parallel_runs_never_both_take_the_last_one(self):
        self.studio.slow = 0.2
        for who in ("ghost/1.1", "ghost/2.1"):
            self.read(key=f"r-{who}", who=who)
        results = []

        def go(who):
            results.append(self.publish(key=f"p-{who}", who=who))

        threads = [threading.Thread(target=go, args=(who,)) for who in ("ghost/1.1", "ghost/2.1")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(r["result"] for r in results), ["made", "refused"], results)
        self.assertIn("over_cap:publish_per_day", [r["why"] for r in results])

    def test_a_ledger_written_before_tags_still_loads_and_plain_caps_count_its_lines(self):
        self.desk.ledger.close()
        reserved = datetime.fromtimestamp(self.now - 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines = [{"v": 1, "seq": 1, "t": "reserve", "id": "rsv_1", "at": reserved, "business": "example", "connection": "content", "act": "publish",
                  "key": "old/1", "who": "ghost/5.1", "run": "ghost/5.1", "amount": 0, "unit": "credits", "period": "2027-01-15",
                  "expires": self.now},
                 {"v": 1, "seq": 2, "t": "call", "id": "rsv_1", "at": reserved},
                 {"v": 1, "seq": 3, "t": "settle", "id": "rsv_1", "at": reserved, "result": "made", "cost": 0, "made_id": ARTICLE, "spent": 0}]
        with open(os.path.join(self.state, acts.LEDGER_NAME), "w") as handle:
            handle.write("".join(json.dumps(line) + "\n" for line in lines))
        self.desk = self.make(config())
        self.read()
        self.assertEqual(self.publish()["why"], "over_cap:publish_per_day", "an untagged line counts for a cap with no `by` or `when`")
        self.assertEqual({c["name"]: c["used"] for c in self.desk.catalog("example")["caps"]}["new_per_week"], {"guides": 0, "blog": 0})

    def test_caps_are_checked_when_the_configuration_loads(self):
        def bad(caps):
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(config(caps=caps)), {"example"})
            return str(caught.exception)

        plain = {"name": "c", "acts": ["publish"], "period": "day", "count": 1}
        self.assertIn("at most 8", bad([dict(plain, name=f"c{n}") for n in range(9)]))
        self.assertIn("unique", bad([plain, plain]))
        self.assertIn("one connection", bad([dict(plain, acts=["publish", "make_video"])]))
        self.assertIn("Google act or a review", bad([dict(plain, acts=["claims_review"])]))
        self.assertIn("day, week or month", bad([dict(plain, period="year")]))
        self.assertIn("`count`", bad([dict(plain, by="field:id", counts={"x": 1})]))
        self.assertIn("`count`", bad([{"name": "c", "acts": ["publish"], "period": "day"}]))
        bad([dict(plain, count=1001)])
        bad([dict(plain, count=True)])
        bad([dict(plain, extra=1)])
        per = {"name": "c", "acts": ["publish"], "period": "week", "by": "requires:section", "counts": {"guides": 1}}
        self.assertIn("values", bad([dict(per, counts={"recipes": 1})]), "a value the dimension never has")
        self.assertIn("no `requires`", bad([dict(per, acts=["attach_file"])]))
        self.assertIn("field:", bad([dict(per, by="section")]))
        self.assertIn("not a field", bad([dict(per, by="field:nothing")]))
        bad([dict(per, by="requires:title")])
        bad([dict(per, counts={})])
        bad([dict(per, when={"requires:state": []})])
        bad([dict(per, when={"requires:state": ["gone"]})])
        bad([dict(per, when={"field:at": [1.5]})])
        bad("not a list")

    # ---- review
    def test_the_broker_reviews_the_document_itself_and_a_publish_requires_its_pass_on_the_current_version(self):
        self.read()
        refused = self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr1")
        self.assertEqual(refused["why"], "requires:claims_review", "a run cannot say it passed")
        review = self.one("claims_review", {"id": ARTICLE}, "cr1")
        self.assertEqual((review["result"], review["made"]["status"], review["cost"]), ("made", "passed", 0), review)
        self.assertEqual(review["review"], {"passed": True, "problems": [], "family": "anthropic", "model": "claude-review"})
        ((url, headers, body),) = self.studio.gateway_calls
        self.assertEqual(url, GATEWAY + "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], f"Bearer {REVIEW_KEY}")
        self.assertEqual((body["model"], body["response_format"], body["messages"][1]["content"]), ("claude-review", {"type": "json_object"}, DOC))
        self.assertTrue(body["messages"][0]["content"].startswith(REVIEW["prompt"]))
        made = self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr2")
        self.assertEqual(made["result"], "made", made)
        self.studio.articles[ARTICLE]["version"] = 4                                   # edited since the review
        self.read(key="r2")
        stale = self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr3")
        self.assertEqual(stale["why"], "requires:claims_review:stale")
        self.studio.articles[ARTICLE]["version"] = 3
        self.studio.fail_reads = True
        unverified = self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr4")
        self.assertEqual(unverified["why"], "requires:claims_review:unverified")
        self.assertNotIn(REVIEW_KEY, self.ledger_text())
        self.assertNotIn(DOC, self.ledger_text())

    def test_a_review_that_finds_problems_does_not_pass_and_a_bad_answer_is_a_failure_released(self):
        self.read()
        self.studio.verdict = {"passed": False, "problems": [{"claim": "saves ten hours" + "x" * 400, "why": "no source\x07"}] * 25}
        review = self.one("claims_review", {"id": ARTICLE}, "cr1")
        self.assertEqual((review["result"], review["made"]["status"]), ("made", "not_passed"))
        self.assertEqual(len(review["review"]["problems"]), 20)
        self.assertEqual(len(review["review"]["problems"][0]["claim"]), 300)
        self.assertEqual(review["review"]["problems"][0]["why"], "no source ")
        self.assertEqual(self.one("publish_reviewed", {"id": ARTICLE, "at": self.at(13)}, "pr1")["why"], "requires:claims_review")
        self.studio.verdict = {"passed": True, "problems": [{"claim": "x", "why": "y"}]}
        self.assertEqual(self.one("claims_review", {"id": ARTICLE}, "cr2")["made"]["status"], "not_passed", "passed only with no problem")
        for raw, why in ((b"not json", "review_failed:not_json"),
                         (json.dumps({"choices": [{"message": {"content": "Looks fine to me!"}}]}).encode(), "review_failed:not_json"),
                         (json.dumps({"choices": [{"message": {"content": json.dumps({"passed": "yes", "problems": []})}}]}).encode(),
                          "review_failed:ill_shaped"),
                         (json.dumps({"choices": [{"message": {"content": json.dumps({"passed": True, "problems": [], "note": "x"})}}]}).encode(),
                          "review_failed:ill_shaped")):
            self.studio.gateway_raw = raw
            failed = self.one("claims_review", {"id": ARTICLE}, "cr3")
            self.assertEqual((failed["result"], failed["why"]), ("failed", why))
        self.studio.gateway_raw = None
        self.studio.verdict = {"passed": True, "problems": []}
        self.assertEqual(self.one("claims_review", {"id": ARTICLE}, "cr3")["result"], "made", "released: the same key may ask again")
        os.remove(os.path.join(self.accounts, "example", "review_key"))
        self.assertEqual(self.one("claims_review", {"id": ARTICLE}, "cr4")["why"], "review:no_key")

    def test_a_review_obeys_the_switches_and_the_stop(self):
        self.restart(config(connection_switches={"content": "off", "studio": "on", "cli": "on"}))
        self.assertEqual(self.one("claims_review", {"id": ARTICLE}, "cr1")["why"], "connection_off:content")
        self.restart(config())
        with open(os.path.join(self.creds, "example", "acts_stop"), "w") as handle:
            handle.write("stop")
        self.assertEqual(self.one("claims_review", {"id": ARTICLE}, "cr2")["why"], "stopped")
        self.assertEqual(self.studio.gateway_calls, [])

    def test_a_review_by_a_writer_s_family_and_other_bad_reviews_are_refused_when_the_configuration_loads(self):
        def bad(change, **site):
            data = config(**site)
            change(data["businesses"]["example"]["acts"][6])
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            return str(caught.exception)

        self.assertIn("writer_families", bad(lambda a: a["model"].update(family="openai")))
        self.assertIn("writer_families", bad(lambda a: None, writer_families=["anthropic"]))
        self.assertIn("gateway", bad(lambda a: a["model"].update(url="http://gateway.example:4000")))
        self.assertIn("accounts folder", bad(lambda a: a["model"].update(key_file="../vault/token")))
        self.assertIn("own_text", bad(lambda a: a["read"].update(doc="section")))
        self.assertIn("read", bad(lambda a: a["read"].update(act="make_video")))
        bad(lambda a: a.update(prompt="x" * 8001))
        bad(lambda a: a.update(answer={"keys": []}))
        bad(lambda a: a["fields"].update(other={"type": "string"}))
        bad(lambda a: a["model"].pop("family"))
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(config(writer_families="openai")), {"example"})

    # ---- carry
    def made_video(self, key="v1", who="schedule/studio/1"):
        result = self.desk.act("example", [{"key": key, "act": "make_video", "arguments": {"prompt": test_acts.PROMPT}}], who)[0]
        self.assertEqual(result["result"], "made")
        return result["made"]["id"]

    def test_a_studio_file_reaches_the_content_system_by_an_address_that_never_leaves_the_broker(self):
        refused = self.one("upload_media_from_job", {"job_id": "9001", "fileName": "clip.mp4"}, "u1")
        self.assertEqual(refused["why"], "carry:not_ours", "a job this business never made")
        job = self.made_video()                                                       # another run made it
        result = self.one("upload_media_from_job", {"job_id": job, "fileName": "clip.mp4", "contentType": "video/mp4"}, "u2")
        self.assertEqual(result["result"], "made", result)
        self.assertEqual(result["carried"]["bucket"], BUCKET)
        self.assertRegex(result["carried"]["object"], r"^[0-9a-f]{12}$")
        tool, sent = self.studio.content_calls[-1]
        self.assertEqual((tool, sent), ("upload_media", {"fileName": "clip.mp4", "contentType": "video/mp4", "url": SIGNED}),
                         "the address and the fields it passes; never the job's id")
        seen = json.dumps(result) + self.ledger_text() + json.dumps(self.lines) + json.dumps(self.desk.catalog("example"))
        seen += json.dumps({str(k): v for k, v in self.desk.reads.items()}, default=str)
        for part in SECRET_PARTS:
            self.assertNotIn(part, seen)

    def test_a_carried_file_s_address_is_held_to_its_host_bucket_and_signature(self):
        job = self.made_video()
        for n, (signed, state, why) in enumerate((
                (SIGNED, "queued", "carry:not_ready"),
                ("", "done", "carry:not_ready"),
                (SIGNED.replace("storage.googleapis.com", "storage.googleapis.com.evil.example"), "done", "carry:bad_source"),
                (SIGNED.replace("https://", "http://"), "done", "carry:bad_source"),
                (SIGNED.replace("storage.googleapis.com", "user@storage.googleapis.com"), "done", "carry:bad_source"),
                (SIGNED.replace("storage.googleapis.com", "storage.googleapis.com:8443"), "done", "carry:bad_source"),
                (SIGNED.replace(BUCKET, "someone-elses-bucket"), "done", "carry:bad_source"),
                (SIGNED.replace(f"/{BUCKET}/", f"/{BUCKET}/../other/"), "done", "carry:bad_source"),
                (SIGNED + "&alt=media", "done", "carry:bad_source"),
                (SIGNED + "&X-Goog-Date=again", "done", "carry:bad_source"),
                (SIGNED + "#frag", "done", "carry:bad_source"))):
            self.studio.signed, self.studio.job_state = signed, state
            result = self.one("upload_media_from_job", {"job_id": job}, f"u{n}")
            self.assertEqual((result["result"], result["why"]), ("refused", why), signed)
        self.assertNotIn("upload_media", [t for t, _a in self.studio.content_calls])
        self.studio.signed, self.studio.job_state = SIGNED.replace("storage.googleapis.com", "storage.googleapis.com:443"), "done"
        self.assertEqual(self.one("upload_media_from_job", {"job_id": job}, "u-ok")["result"], "made")

    def test_a_carry_is_checked_when_the_configuration_loads(self):
        def bad(change):
            data = config()
            change(data["businesses"]["example"]["acts"][10])
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            return str(caught.exception)

        self.assertIn("host", bad(lambda a: a["from"].update(host="evil.example")))
        for bucket in ("A", "ab", "x" * 64, "goog-bucket", "my..bucket", "1234.5678", "-start"):
            self.assertIn("bucket", bad(lambda a, b=bucket: a["from"].update(bucket=b)))
        self.assertIn("drop", bad(lambda a: a["from"].update(url="state")))
        self.assertIn("read", bad(lambda a: a["from"].update(act="boost_post")))
        self.assertIn("made_by", bad(lambda a: a["from"].update(made_by=["nothing"])))
        self.assertIn("ready", bad(lambda a: a["from"].update(ready=["finished"])))
        self.assertIn("id_field", bad(lambda a: a["from"].update(id_field="fileName")))
        self.assertIn("to.pass", bad(lambda a: a["to"].update(**{"pass": ["job_id"]})))
        self.assertIn("to.field", bad(lambda a: a["to"].update(field="fileName")))
        self.assertIn("outward", bad(lambda a: a.pop("outward")))
        bad(lambda a: a["to"].update(tool="Upload Media"))
        bad(lambda a: a.update(path="/v1/x"))
        bad(lambda a: a["from"].pop("bucket"))

    def test_no_charge_errors_take_24_codes(self):
        codes = ["service_lead_time", "service_weekly_cap", "service_daily_cap", "not_ready", "not_owner", "forbidden", "forbidden_for_service",
                 "invalid", "wrong_state", "unavailable", "not_found", "needs_fixes"]
        data = config()
        data["businesses"]["example"]["acts"][5]["no_charge_errors"] = codes + [f"code_{c}" for c in "abcdefghijkl"]
        site = admin.parse_admin_config(json.dumps(data), {"example"})["example"]
        self.assertEqual(len(site.acts.acts["publish"].no_charge_errors), 24)


class Unchanged(test_acts.Desk):
    """A configuration without any of the new keys behaves as before."""

    def test_no_new_keys_no_new_rules(self):
        site = self.desk.site("example")
        self.assertEqual((site.caps, site.outward_connections, site.writer_families), ((), None, ()))
        self.assertTrue(all(not a.requires and a.review is None and a.carry is None for a in site.acts.values()))
        self.assertNotIn("caps", self.desk.catalog("example"))
        self.assertEqual(self.act()["result"], "made")
        self.assertNotIn('"tag"', self.ledger_text())


# The desk's own tests run in test_acts.py, on its own configuration; these
# classes borrow its set-up only.
for _case in (Rules, Unchanged):
    for _name in dir(test_acts.Desk):
        if _name.startswith("test") and _name not in _case.__dict__:
            setattr(_case, _name, None)


if __name__ == "__main__":
    unittest.main()
