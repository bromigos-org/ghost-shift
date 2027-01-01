"""The lead reads what a ticket is worth, twice, with the lab's own model only
(lead/facting.py; docs/lead.md, "The facts on a ticket")."""

import dataclasses
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import facting  # noqa: E402
import test_lead as T  # noqa: E402

KEY = "plane/66666666-6666-4666-8666-000000000021"
GOALS = {"status": "draft", "quarter": "2026-Q4", "reviewed": "2026-11-29", "items": [
    {"id": "G1", "text": "A company sees its work in one place.", "goal": ""}, {"id": "O1", "text": "More visitors pay.", "goal": "G1"},
    {"id": "O2", "text": "Those who pay stay.", "goal": "G1"}, {"id": "N1", "text": "No games.", "goal": ""}]}
TEXT = "Visitors with a European card cannot pay. The sale starts on January 2, 2027. It waits for ACME-12."


def entry(**changes) -> dict:
    return {"key": KEY, "ref": "ACME-21", "title": "Take every card", "text": TEXT, "read": "0123456789ab", "was": [], **changes}


def reading(**changes) -> dict:
    return {"goal": "O1", "quote": "Visitors with a European card cannot pay", "impact": "big", "size": "S", "due": "2027-01-02",
            "due_quote": "The sale starts on January 2, 2027", "waits": ["ACME-12"], **changes}


class Reads(T.Base):
    def setUp(self):
        self.for_facts = [entry()]
        super().setUp()
        self.one, self.two, self.seen = reading(), reading(), []

        def local(body):
            self.seen.append(body)
            return 200, json.dumps(self.two if "Be hard to convince" in body["messages"][0]["content"] else self.one)
        self.local = local
        self.frontier = lambda model, body: self.fail("only the lab's own model reads")
        self.load = {"waiting": 0.0, "ttft": 0.4}
        self.slept, self.asked = [], []
        self.lead.settings = dataclasses.replace(self.lead.settings, facts_load=("http://prometheus.example:9090", '{namespace="vllm-qwen"}'))
        self.lead.facting.opener, self.lead.facting.sleep = self.prometheus, self.slept.append

    def prometheus(self, request, seconds):
        self.asked.append(request.full_url)
        value = self.load["waiting" if "num_requests_waiting" in request.full_url else "ttft"]
        return io.BytesIO(json.dumps({"status": "success", "data": {"result": [{"value": [0, str(value)]}]}}).encode())

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_facts": self.for_facts, "goals": GOALS}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def body(self) -> dict:
        self.assertEqual(self.lead.facting.pass_once(), 1)
        return json.loads(self.taken[-1]["body"])

    def test_two_readings_make_one_answer_the_broker_and_the_tick_take(self):
        self.assertEqual(self.body(), {**reading(), "read": "0123456789ab", "was": []})
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["decision"], sent["key"], sent["repo"], sent["paths"], sent["size"]), ("words", "facts", KEY, "", [], 1))
        import broker as broker_mod
        from agentlib import policy, ticketfacts
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "facts", "and the tick")
        self.assertEqual(ticketfacts.parse(sent["body"])["goal"], "O1")
        self.assertEqual(len(self.seen), 2, "two calls")
        first, second = (body["messages"][0]["content"] for body in self.seen)
        self.assertLess(first.index("- O1:"), first.index("- O2:"))
        self.assertLess(second.index("- O2:"), second.index("- O1:"), "the goals in another order")
        self.assertNotIn("N1", first)
        self.assertEqual(self.lead.facting.pass_once(), 0, "read once")
        self.assertEqual(self.make().facting.waiting(), [], "a restart remembers it from the log")

    def test_paced_tagged_logged_and_only_at_night(self):
        self.body()
        self.assertEqual(self.slept[:1], [facting.CALL_GAP_SECONDS], "one start every 20 s")
        self.assertTrue(all('namespace%3D%22vllm-qwen%22' in url for url in self.asked), self.asked)
        sent = [json.loads(call["body"]) for call in self.gateway.seen if call["path"] == "/v1/chat/completions"]
        self.assertTrue(sent and all(body["metadata"] == {"tags": ["ticket-facts"]} and "no-log" not in body for body in sent), sent)
        from datetime import datetime, timezone
        hours = [h for h in range(24) if facting.in_hours(datetime(2027, 1, 15, h, tzinfo=timezone.utc))]
        self.assertEqual(hours, [7, 8, 9, 10, 11, 12, 13, 14], "23:00 to 07:00 Pacific in winter")

    def test_it_pauses_while_the_model_is_busy_and_never_reads_blind(self):
        for load, why in (({"waiting": 2.0, "ttft": 0.4}, "2 requests wait"), ({"waiting": 0.0, "ttft": 6.0}, "first token takes 6.0 s")):
            self.load = load
            self.assertIn(why, facting.busy(self.lead.settings.facts_load, self.prometheus))
            self.assertEqual(self.lead.facting.pass_once(), 0)
        self.assertEqual(self.seen, [], "not one call to the model")
        self.load = {"waiting": 0.0, "ttft": float("nan")}
        self.assertEqual(facting.busy(self.lead.settings.facts_load, self.prometheus), "", "no traffic is not slow")
        self.assertIn("no load check", facting.busy(()))
        for bad in ({"prometheus": "not an address"}, {"prometheus": "http://p:9090", "selector": "namespace=x"}, {"extra": 1}):
            with self.assertRaises(T.lead.SettingsError, msg=bad):
                T.lead.parse_settings(json.dumps(self.settings_dict(facts_load=bad)))
        made = T.lead.parse_settings(json.dumps(self.settings_dict(facts_load={"prometheus": "http://p:9090/", "selector": '{namespace="vllm-qwen"}'})))
        self.assertEqual(made.facts_load, ("http://p:9090", '{namespace="vllm-qwen"}'))
        self.lead.facting.clock = lambda: 1800000000.0 + 12 * 3600     # 16:00 Pacific
        self.load = {"waiting": 0.0, "ttft": 0.4}
        self.assertEqual(self.lead.facting.pass_once(), 0)
        self.assertEqual(self.seen, [])

    def test_where_they_differ_the_lower_one_counts(self):
        self.two = reading(goal="O2", quote="cannot pay. The sale", impact="little", size="L", due="2027-01-03", waits=[])
        said = self.body()
        self.assertEqual((said["goal"], said["impact"], said["size"], said["due"], said["due_quote"], said["waits"]), ("O2", "little", "L", "", "", []))

    def test_no_goal_takes_both(self):
        none = reading(goal="none", quote="", impact="", due="", due_quote="", waits=[])
        self.assertEqual({k: facting.settle(reading(), none)[k] for k in ("goal", "impact")}, {"goal": "O1", "impact": "little"})
        self.assertEqual({k: facting.settle(none, none)[k] for k in ("goal", "impact")}, {"goal": "none", "impact": ""})
        self.assertEqual(facting.settle(reading(), reading(goal="upkeep", quote=""))["goal"], "upkeep", "the same impact: the plainer goal")

    def test_an_answer_that_cannot_be_read_is_tried_again_and_never_bought(self):
        for bad in (reading(goal="O9"), reading(goal="N1"), reading(quote="it would move the goal a lot"), reading(size="XL"), reading(impact="huge"), {"goal": "O1"}):
            self.assertIsNone(facting.parse_reading(json.dumps(bad), T.lead.strict_object, {"O1": ""}, entry()), bad)
        self.two = {"goal": "O1"}
        self.assertEqual((self.lead.facting.pass_once(), self.taken), (0, []))
        start = self.lead.facting.clock()
        for n in range(1, facting.MAX_SENDS + 2):
            self.lead.facting.clock = lambda n=n: start + n * facting.RESEND_SECONDS
            self.lead.facting.pass_once()
        self.assertEqual(len(self.seen), 2 * facting.MAX_SENDS, "three tries in all")

    def test_a_given_goal_is_the_one_both_readings_judge(self):
        self.for_facts = [entry(goal="O2")]
        self.one = self.two = reading(goal="O2", quote="")
        self.assertEqual(self.body()["goal"], "O2")
        self.assertTrue(all("already given: O2" in body["messages"][0]["content"] for body in self.seen))
        self.assertIsNone(facting.parse_reading(json.dumps(reading()), T.lead.strict_object, {"O1": "", "O2": ""}, entry(goal="O2")),
                          "another goal than the one given is no reading")

    def test_it_reads_again_only_new_words_on_labels_still_its_own(self):
        self.body()
        given = ["goal:O1", "impact:big", "size:S"]
        due = lambda **changes: self.lead.facting.due(entry(**changes))  # noqa: E731
        self.assertFalse(due(was=given))
        self.assertTrue(due(was=given, read="ba9876543210"), "its words changed")
        self.assertFalse(due(was=["goal:O2", "impact:big", "size:S"], read="ba9876543210"), "a person changed a label")
        fresh = entry(key=KEY[:-2] + "99")
        self.assertTrue(self.lead.facting.due(fresh))
        self.assertTrue(self.lead.facting.due({**fresh, "was": ["goal:O1"]}), "half of the facts")
        self.assertFalse(self.lead.facting.due({**fresh, "was": given}), "a whole set somebody gave stays")


for _name in [name for name in dir(T.Base) if name.startswith("test_")]:
    setattr(Reads, _name, None)

if __name__ == "__main__":
    unittest.main()
