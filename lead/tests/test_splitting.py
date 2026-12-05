"""The lead splits a tracker item that names several repositories into one
part per repository (lead/splitting.py; docs/lead.md, "Grooming the
backlog"): items from the feed's `for_parts`, the parts from the local model
(the frontier when its answer cannot be read), handed to the broker as a
`parts` request in the shape the broker and the tick take. The stand-in
gateway and broker are the lead's tests' own (test_lead.py)."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import splitting  # noqa: E402

KEY = "plane/66666666-6666-4666-8666-000000000021"


def item(**changes) -> dict:
    base = {"key": KEY, "ref": "ACME-21", "repos": ["app", "web"], "title": "Show the export field", "what": "The site sends a field the app shows.",
            "why": "People need it.", "if_accepted": "Both change.", "details": "app and web."}
    base.update(changes)
    return base


def answer(*parts, who="local"):
    parts = parts or ({"repo": "app", "title": f"The app shows the field ({who})", "what": "The app reads the export field and shows it on the result screen.",
                       "done_when": "Done when: a test in the app reads the field and the screen shows it."},
                      {"repo": "web", "title": "The site sends the field", "what": "The site's form sends the export field with every upload.",
                       "done_when": "the site's form test sends the field with the upload."})
    return json.dumps({"parts": list(parts)})


class Parts(T.Base):
    def setUp(self):
        self.for_parts = [item()]
        super().setUp()
        self.local = lambda body: (200, answer())
        self.frontier = lambda model, body: (200, answer(who="frontier"))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_parts": self.for_parts}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_the_parts_go_to_the_broker_in_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["paths"], sent["size"]),
                         ("parts", "parts", KEY, "parts", "", [], 1))
        parts = json.loads(sent["body"])
        self.assertEqual([p["repo"] for p in parts], ["app", "web"])
        self.assertEqual(parts[0]["done_when"], "a test in the app reads the field and the screen shows it.", "\"Done when\" in front is taken off")
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(self.lead.splitting.pass_once(), 0, "split once")
        self.assertEqual(self.make().splitting.waiting(), [], "a restart remembers it from the log")

    def test_listed_again_after_an_hour_it_is_sent_again_boundedly(self):
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        start = self.lead.splitting.clock()
        self.assertEqual(self.lead.splitting.pass_once(), 0, "listed again at once: the tick's feed is older than the send")
        for n in range(1, splitting.MAX_SENDS):
            self.lead.splitting.clock = lambda n=n: start + n * splitting.RESEND_SECONDS
            self.assertEqual(self.lead.splitting.pass_once(), 1, f"send {n + 1}")
        self.lead.splitting.clock = lambda: start + 10 * splitting.RESEND_SECONDS
        self.assertEqual(self.lead.splitting.pass_once(), 0, "never more than MAX_SENDS")
        self.assertEqual(len({s["request_id"] for s in self.taken}), splitting.MAX_SENDS)

    def test_the_frontier_when_the_local_answer_cannot_be_read(self):
        self.local = lambda body: (200, answer({"repo": "app", "title": "Only one part here", "what": "x" * 30, "done_when": "y" * 30}))
        self.lead.splitting.pass_once()
        self.assertIn("(frontier)", json.loads(self.taken[-1]["body"])[0]["title"])

    def test_nothing_is_sent_when_neither_answer_can_be_read(self):
        self.local = lambda body: (200, "Sure! Here are the parts.")
        self.frontier = lambda model, body: (200, "no")
        self.assertEqual(self.lead.splitting.pass_once(), 0)
        self.assertEqual(self.taken, [])

    def test_an_entry_of_another_shape_is_not_split(self):
        self.for_parts = [item(repos=["app"]), item(key="plane/x"), item(repos="app,web")]
        self.assertEqual(self.lead.splitting.waiting(), [])

    def test_answers_are_read_strictly(self):
        def parse(text, repos=("app", "web")):
            return splitting.parse_parts(text, list(repos), T.lead.strict_object, T.lead.text_ok)
        self.assertEqual([p["repo"] for p in parse(answer())], ["app", "web"])
        one = json.loads(answer())["parts"]
        bad = [answer(one[0]), answer(one[0], dict(one[1], repo="api")), answer(one[0], one[0]), answer(one[0], dict(one[1], extra=1)),
               answer(one[0], dict(one[1], done_when="short")), answer(one[0], dict(one[1], title="")), "not json",
               json.dumps({"parts": one, "more": 1})]
        for text in bad:
            self.assertIsNone(parse(text), text)
        self.assertIsNone(parse(answer(), repos=("app", "web", "api")), "every repository, each once")


if __name__ == "__main__":
    unittest.main()
