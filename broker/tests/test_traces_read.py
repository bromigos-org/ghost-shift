"""POST /v1/traces/costs (tracesread.py; agents docs/schedules.md "Model
costs and quality"): one business's model usage from the lab's trace store,
counted by code from its own generations, for a schedule's observe job and
nobody else; never another business's spans, never a prompt."""

import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tracesread  # noqa: E402
import test_broker  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402

PUBLIC, SECRET = "pk-lf-" + "a" * 32, "sk-lf-" + "b" * 40
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def generation(model="claude-opus-5.5", company="example", ticket="app#7", family="claude", workflow="work", inp=1000, out=100, cost=0.0,
               day="2026-12-01", **meta):
    return {"type": "GENERATION", "model": model, "startTime": f"{day}T10:00:00.000Z", "usageDetails": {"input": inp, "output": out},
            "costDetails": {"total": cost} if cost else {},
            "metadata": {"company": company, "ticket": ticket, "family": family, "workflow": workflow, "project": "app", **meta},
            "input": "NEVER LEAVES"}


class Store:
    """A stand-in Langfuse: the observations API, paged, filtered by its
    `filter` parameter; and the scores API as Langfuse 4.80.0 answered it in
    a local run (2026-12-02): POST /api/public/scores takes an id (the same
    id again replaces the score), a traceId, a name, a value and a dataType,
    and refuses a boolean that is not 0 or 1; GET /api/public/v3/scores pages
    with a cursor, filters by fromTimestamp and gives metadata with
    fields=core,details. The v1 and v2 score reads answer 404 in v4's
    events_only mode, so they are refused here too."""

    def __init__(self, observations, fail=None, scores=None):
        self.observations, self.fail, self.asked = observations, fail, []
        self.scores = {s["id"]: s for s in scores or []}

    def __call__(self, request, timeout=None):
        self.asked.append(request)
        if self.fail:
            raise self.fail
        url = urllib.parse.urlsplit(request.full_url)
        if url.path == "/api/public/scores" and request.get_method() == "POST":
            body = json.loads(request.data)
            if not {"id", "traceId", "name", "value", "dataType"} <= set(body) or body["dataType"] not in ("NUMERIC", "BOOLEAN", "CATEGORICAL") \
                    or (body["dataType"] == "BOOLEAN" and body["value"] not in (0, 1)):
                raise urllib.error.HTTPError(request.full_url, 400, "Invalid request data", {}, io.BytesIO(b"{}"))
            self.scores[body["id"]] = {**body, "timestamp": "2026-12-02T19:00:00.000Z",
                                       "value": bool(body["value"]) if body["dataType"] == "BOOLEAN" else body["value"]}
            return io.BytesIO(json.dumps({"id": body["id"]}).encode())
        if url.path == "/api/public/v3/scores":
            query = urllib.parse.parse_qs(url.query)
            since = query["fromTimestamp"][0]
            found = [{k: v for k, v in s.items() if k != "traceId" and (k != "metadata" or "details" in query["fields"][0])}
                     for s in self.scores.values() if s["timestamp"] >= since]
            start = int(query.get("cursor", ["0"])[0])
            page = found[start:start + int(query["limit"][0])]
            nxt = start + len(page)
            return io.BytesIO(json.dumps({"data": page, "meta": {"cursor": str(nxt)} if nxt < len(found) else {}}).encode())
        if url.path != "/api/public/v2/observations":
            raise urllib.error.HTTPError(request.full_url, 404, "not in events_only mode", {}, io.BytesIO(b"{}"))
        query = urllib.parse.parse_qs(url.query)
        filters = json.loads(query["filter"][0])
        key, value = next(f["value"][0].split(":", 1) for f in filters if f["column"] == "tags")
        # A company's tag, or a shared plan's (`plan:<name>`, every company's: the pool's totals).
        mine = [o for o in self.observations if o["metadata"].get(key) == value]
        start = int(query.get("cursor", ["0"])[0])
        page = mine[start:start + int(query["limit"][0])]
        nxt = start + len(page)
        body = {"data": page, "meta": {"cursor": str(nxt)} if nxt < len(mine) else {}}
        return io.BytesIO(json.dumps(body).encode())


def desk(tmp, store, businesses=("example",)):
    with open(os.path.join(tmp, "public_key"), "w") as handle:
        handle.write(PUBLIC)
    with open(os.path.join(tmp, "secret_key"), "w") as handle:
        handle.write(SECRET)
    config = tracesread.parse_traces_config(json.dumps({"url": "http://langfuse-web.traces:3000", "businesses": list(businesses)}),
                                            {"example", "empty"})
    return tracesread.TracesDesk(config, tmp, opener=store, clock=lambda: NOW)


class Counts(unittest.TestCase):
    def test_counted_by_model_family_ticket_and_day_with_coverage(self):
        found = tracesread.aggregate([generation(cost=0.5), generation(model="gpt-6.2-sol", family="gpt", ticket="app#8", inp=500),
                                      generation(ticket="", workflow="work", family="", day="2026-12-02")], 7, NOW)
        self.assertEqual((found["totals"]["calls"], found["totals"]["input_tokens"], found["totals"]["api_equivalent_usd"]), (3, 2500, 0.5))
        self.assertEqual([(r["name"], r["calls"]) for r in found["by"]["model"]], [("claude-opus-5.5", 2), ("gpt-6.2-sol", 1)])
        self.assertEqual([t["ticket"] for t in found["tickets"]], ["app#7", "app#8"])
        self.assertEqual([d["day"] for d in found["per_day"]], ["2026-12-01", "2026-12-02"])
        self.assertEqual((found["coverage"]["no_ticket"], found["coverage"]["no_family"]), (1, 1))
        self.assertEqual(found["coverage"]["unpriced_models"], [{"model": "claude-opus-5.5", "calls": 1}, {"model": "gpt-6.2-sol", "calls": 1}])
        self.assertNotIn("NEVER LEAVES", json.dumps(found))


class Quality(unittest.TestCase):
    def test_quality_by_family_and_model_from_the_business_s_own_scores(self):
        def score(name, value, family="claude", model="claude-opus-5.5", company="example"):
            return {"name": name, "value": value, "metadata": {"company": company, "family": family, "model": model}}
        found = tracesread.quality([score("merged_7d", True), score("merged_7d", False), score("reverted_30d", False),
                                    score("review_verdict", "approve"), score("review_verdict", "reject"), score("merged_hours", 3.0),
                                    score("merged_hours", 5.0), score("merged_7d", True, family="gpt", model="gpt-6.2-sol"), score("odd_name", 1)])
        claude = next(r for r in found["family"] if r["name"] == "claude")
        self.assertEqual((claude["merged_7d"], claude["reverted_30d"]), ({"yes": 1, "no": 1}, {"yes": 0, "no": 1}))
        self.assertEqual((claude["reviews"], claude["merged_hours_median"]), ({"approve": 1, "reject": 1}, 4.0))
        self.assertEqual(next(r for r in found["model"] if r["name"] == "gpt-6.2-sol")["merged_7d"], {"yes": 1, "no": 0})

    def test_a_run_s_trace_is_named_as_the_engine_names_it(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        from agentlib import traces
        self.assertEqual(tracesread.run_trace_id("bromigos", 4242), traces.run_trace_id("Bromigos", 4242))
        self.assertNotEqual(tracesread.run_trace_id("bromigos", 4242), tracesread.run_trace_id("exampleco", 4242), "a business names only its own")


class ScoresRoute(test_broker.Case):
    def ask(self, body, token=None):
        token = token or sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", "/v1/traces/scores", {"authorization": f"Bearer {token}"}, "192.0.2.50", json.dumps(body).encode())

    SCORE = {"run": 4242, "name": "merged_7d", "value": True, "key": "app#7@20261201T100000Z", "family": "claude", "model": "claude-opus-5.5",
             "ticket": "app#7"}

    def test_scores_go_on_the_run_s_trace_once_whatever_the_repeats(self):
        store = Store([])
        self.broker.traces = desk(self.dir.name, store)
        for _ in range(2):
            status, payload = self.ask({"scores": [self.SCORE, dict(self.SCORE, name="review_verdict", value="approve", key="abc:1")]})
            self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(json.loads(payload)["written"], 2)
        self.assertEqual(len(store.scores), 2, "the same score again replaces it")
        written = next(s for s in store.scores.values() if s["name"] == "merged_7d")
        self.assertEqual((written["traceId"], written["dataType"], written["value"]), (tracesread.run_trace_id("example", 4242), "BOOLEAN", True))
        self.assertEqual(written["metadata"]["company"], "example", "the broker names the business, never the request")
        line = [e for e in self.lines if e.get("event") == "traces_scores"][-1]
        self.assertEqual((line["decision"], line["scores"]), ("served", 2))

    def test_only_known_scores_of_the_right_kind(self):
        self.broker.traces = desk(self.dir.name, Store([]))
        for bad in ({"scores": [dict(self.SCORE, name="vibes")]}, {"scores": [dict(self.SCORE, value="yes")]},
                    {"scores": [dict(self.SCORE, name="review_verdict", value="lgtm")]}, {"scores": [dict(self.SCORE, trace="0" * 32)]},
                    {"scores": [dict(self.SCORE, run=-1)]}, {"scores": [dict(self.SCORE, key="a b")]}, {"scores": []},
                    {"scores": [self.SCORE] * 501}, {"scores": [self.SCORE], "company": "other"}):
            self.assertEqual(self.ask(bad)[0], 400, bad if len(json.dumps(bad)) < 300 else "too many")

    def test_who_may_write(self):
        self.broker.traces = desk(self.dir.name, Store([]))
        self.assertEqual(self.ask({"scores": [self.SCORE]}, token=sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403)
        self.broker.traces = None
        self.assertEqual(self.ask({"scores": [self.SCORE]})[0], 404)

    def test_the_costs_answer_carries_the_business_s_quality_only(self):
        store = Store([generation()], scores=[
            {"id": "a" * 32, "traceId": "t", "name": "merged_7d", "value": True, "dataType": "BOOLEAN", "timestamp": "2026-12-01T00:00:00.000Z",
             "metadata": {"company": "example", "family": "claude", "model": "claude-opus-5.5"}},
            {"id": "b" * 32, "traceId": "t", "name": "merged_7d", "value": False, "dataType": "BOOLEAN", "timestamp": "2026-12-01T00:00:00.000Z",
             "metadata": {"company": "other", "family": "secret-family", "model": "secret-model"}}])
        self.broker.traces = desk(self.dir.name, store)
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        status, payload = self.broker.handle("POST", "/v1/traces/costs", {"authorization": f"Bearer {token}"}, "192.0.2.50", b'{"days": 7}')
        self.assertEqual(status, 200)
        quality = json.loads(payload)["quality"]
        self.assertEqual([r["name"] for r in quality["family"]], ["claude"])
        self.assertNotIn("secret", payload.decode(), "never another business's scores")


class Route(test_broker.Case):
    def ask(self, body=None, token=None):
        token = token or sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", "/v1/traces/costs", {"authorization": f"Bearer {token}"}, "192.0.2.50",
                                  json.dumps({"days": 7} if body is None else body).encode())

    def test_its_own_spans_only_paged_and_said_in_counts(self):
        store = Store([generation() for _ in range(1500)] + [generation(company="other", model="secret-model")])
        self.broker.traces = desk(self.dir.name, store)
        status, payload = self.ask()
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        self.assertEqual(document["totals"]["calls"], 1500, "two pages")
        self.assertNotIn("secret-model", payload.decode(), "never another business's spans")
        self.assertEqual(len([r for r in store.asked if "/v2/observations" in r.full_url]), 2 + len(tracesread.POOLED),
                         "two pages of its own, and each shared plan's pool once")
        self.assertEqual(len(store.asked), 3 + len(tracesread.POOLED), "and one page of scores for the quality")
        self.assertTrue(store.asked[0].headers["Authorization"].startswith("Basic "))
        line = [e for e in self.lines if e.get("event") == "traces_costs"][-1]
        self.assertEqual((line["decision"], line["generations"]), ("served", 1500))
        self.assertNotIn(SECRET, json.dumps(self.lines))

    def test_a_shared_plan_s_pool_is_every_company_s_use_in_counts_only(self):
        """The Claude accounts, the ChatGPT plan and the Copilot plan are one
        price for every company: the answer carries each pool's tokens over
        all of them, a sum, so a company's share of the price is its share of
        the use (agents agentlib/costs.py). Nothing else of another company."""
        store = Store([generation(plan="claude-max", inp=1000, out=0), generation(plan="claude-max", company="other", model="secret-model", inp=3000, out=0),
                       generation(plan="chatgpt", company="other", model="secret-model", inp=500, out=500), generation(plan="lab", inp=9000, out=0)])
        self.broker.traces = desk(self.dir.name, store)
        status, payload = self.ask()
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(payload)
        self.assertEqual(document["pool"], {"claude-max": {"tokens": 4000, "calls": 2}, "chatgpt": {"tokens": 1000, "calls": 1},
                                            "copilot": {"tokens": 0, "calls": 0}})
        self.assertNotIn("secret-model", payload.decode())
        self.assertNotIn("other", payload.decode())

    def test_who_may_ask_and_what(self):
        self.broker.traces = desk(self.dir.name, Store([]))
        self.assertEqual(self.ask(token=sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403, "the tick's identity is not this one")
        self.assertEqual(self.ask({"days": 400})[0], 400)
        self.assertEqual(self.ask({"days": 7, "prompt": True})[0], 400)
        self.broker.traces = None
        self.assertEqual(self.ask()[0], 404, "no store configured")

    def test_a_store_that_does_not_answer_is_502(self):
        self.broker.traces = desk(self.dir.name, Store([], fail=urllib.error.URLError("refused")))
        self.assertEqual(self.ask()[0], 502)

    def test_the_config_is_strict(self):
        for wrong in ({"url": "ftp://x", "businesses": ["example"]}, {"url": "http://x:3000", "businesses": ["nobody"]},
                      {"url": "http://x:3000", "businesses": [], "key": "y"}):
            with self.assertRaises(tracesread.TracesConfigError):
                tracesread.parse_traces_config(json.dumps(wrong), {"example"})


if __name__ == "__main__":
    unittest.main()
