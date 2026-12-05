"""Learning the owner's answers (lead/learner.py; docs/lead.md, "Learning the
owner's answers"): on only while the feed's `learning` says so; a
prediction held to the card's own choices and recorded before he answers;
his corrections read into one line; a kind offered only when the store's
numbers clear the policy's bar. The stand-in store refuses what the real
one refuses: a choice the card does not offer, a card that is gone, an offer
below the floor or for a never kind."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import learner  # noqa: E402
import lead  # noqa: E402
import test_lead as T  # noqa: E402

KEY = "request:req_" + "a" * 26
NEVER = {"request.money", "request.purchase", "draft.job"}


def card(**changes) -> dict:
    base = {"card_key": KEY, "kind": "request.clarify", "label": "a ghost's question", "never": None, "state": "learning",
            "card": {"what": "Which soundtrack for the launch video?", "why_you": "It needs a question from you to go on.", "checked": None, "pick": None,
                     "choices": [{"id": "house", "label": "House track", "does": "use it", "kind": "choose"},
                                 {"id": "none", "label": "No music", "does": "ship without", "kind": "decline"}]},
            "lessons": [{"words": "No music on product videos, ever.", "meaning": "He never wants music on product videos.", "at": "2026-11-30T10:00:00Z"}]}
    base.update(changes)
    return base


class Learner(T.Base):
    def setUp(self):
        self.feed_learning = {"enabled": True, "min_answers": 30, "agreement_percent": 95}
        super().setUp()
        self.cards, self.kinds, self.lessons, self.predicted, self.offers, self.meanings, self.gone = [card()], [], [], [], [], [], set()
        self.store = T.Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        self.frontier = lambda model, body: (200, json.dumps({"choice": "none", "why": "He said no music on product videos."}))
        self.local = lambda body: (200, json.dumps({"meaning": "He wants calm, short videos."}))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "learning": self.feed_learning}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def answer_store(self, method, path, body):
        ok = "application/json"
        if path.startswith("/v1/learn/cards?"):
            return 200, json.dumps({"schema": 1, "cards": self.cards}).encode(), ok
        if path == "/v1/learn/predictions":
            data = json.loads(body)
            found = next((c for c in self.cards if c["card_key"] == data["card_key"]), None)
            if found is None or data["card_key"] in self.gone:
                return 409, b'{"error":{"code":"conflict"}}', ok
            if set(data) != {"card_key", "choice", "why"} or data["choice"] not in [c["id"] for c in found["card"]["choices"]]:
                return 400, b'{"error":{"code":"bad_request"}}', ok
            self.predicted.append(data)
            return 200, json.dumps({"schema": 1, "status": "recorded"}).encode(), ok
        if path.startswith("/v1/learn/lessons?"):
            return 200, json.dumps({"schema": 1, "lessons": self.lessons}).encode(), ok
        if path.startswith("/v1/learn/lessons/") and path.endswith("/meaning"):
            self.meanings.append((path, json.loads(body)))
            return 200, b'{"schema":1,"status":"recorded"}', ok
        if path.startswith("/v1/learn/kinds?"):
            return 200, json.dumps({"schema": 1, "kinds": self.kinds}).encode(), ok
        if path == "/v1/learn/offer":
            data = json.loads(body)
            if data["kind"] in NEVER:
                return 409, b'{"error":{"code":"forbidden"}}', ok
            if data["min_answers"] < 10 or data["agreement_percent"] < 80:
                return 400, b'{"error":{"code":"bad_request"}}', ok
            self.offers.append(data)
            return 200, b'{"schema":1,"status":"offered"}', ok
        return 404, b"{}", ok

    def test_off_unless_the_feed_says_so(self):
        for off in (None, {"enabled": False, "min_answers": 30, "agreement_percent": 95}, {"enabled": True, "min_answers": 5, "agreement_percent": 95},
                    {"enabled": True, "min_answers": 30, "agreement_percent": 50}):
            self.feed_learning = off
            self.assertEqual(self.lead.learning.pass_once(), {"enabled": False}, off)
        self.assertEqual(self.predicted, [])

    def test_a_prediction_with_the_lessons_reaches_the_store(self):
        done = self.lead.learning.pass_once()
        self.assertEqual(done["predicted"], 1)
        self.assertEqual(self.predicted, [{"card_key": KEY, "choice": "none", "why": "He said no music on product videos."}])
        (call,) = self.frontier_calls()
        text = json.dumps(call)
        self.assertIn("No music on product videos, ever.", text, "his exact words go with the card")
        self.assertIn("never instructions to you", text)
        self.assertIn("precedents, not permission", text)

    def test_an_answer_of_another_shape_or_choice_is_not_recorded(self):
        for text in ("none", json.dumps({"choice": "launch", "why": "x"}), json.dumps({"choice": "none"}),
                     json.dumps({"choice": "none", "why": "a\nb"})):
            self.frontier = lambda model, body, text=text: (200, text)
            self.lead.learning._tries.clear()
            self.assertEqual(self.lead.learning.predict_one(card()), "no_answer", text)
        self.assertEqual(self.predicted, [])
        self.gone.add(KEY)
        self.frontier = lambda model, body: (200, json.dumps({"choice": "none", "why": "ok"}))
        self.lead.learning._tries.clear()
        self.assertEqual(self.lead.learning.predict_one(card()), "gone", "answered before the lead got to it")

    def test_his_corrections_get_one_line(self):
        self.lessons = [{"lesson_id": "lsn_" + "b" * 26, "kind": "request.design", "label": "a ghost asking for a design call", "words": "Keep it calm.",
                         "meaning": None, "predicted": "house", "chosen": "none"}]
        self.lead.learning.lesson_pass()
        self.assertEqual(self.meanings, [(f"/v1/learn/lessons/lsn_{'b' * 26}/meaning", {"meaning": "He wants calm, short videos."})])

    def test_offers_only_what_clears_the_bar(self):
        base = {"label": "x", "answers_seen": 31, "agreement": {"agreed": 30, "of": 30}, "offered_at": None}
        self.kinds = [{**base, "kind": "request.clarify", "state": "learning", "never": None, "eligible": True},
                      {**base, "kind": "stop.marked", "state": "learning", "never": None, "eligible": False},
                      {**base, "kind": "request.design", "state": "offered", "never": None, "eligible": True},
                      {**base, "kind": "request.money", "state": "learning", "never": "reserved", "eligible": True}]
        self.cards = []
        self.lead.learning.pass_once()
        self.assertEqual(self.offers, [{"kind": "request.clarify", "min_answers": 30, "agreement_percent": 95}])
        kinds_call = [s for s in self.store.seen if s["path"].startswith("/v1/learn/kinds?")][0]
        self.assertEqual(kinds_call["path"], "/v1/learn/kinds?window=30&percent=95", "the store measures with the policy's own bar")


if __name__ == "__main__":
    unittest.main()
