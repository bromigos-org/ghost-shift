"""The lead answers a ghost's question to work no ghost is on
(lead/ghostasks.py; docs/lead.md, "A question no ghost can answer"): in
words, only from the tickets the store shows it; what is a person's, and
what it cannot stand behind, goes on to the coordinator. The stand-in
gateway, broker and store are the lead's tests' own."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
from test_lead import Base, Server  # noqa: E402

MSG = "msg_" + "q" * 26


def ask(**changes) -> dict:
    return {"message_id": MSG, "question": "Which commit holds part 2's output?", "asked_at": "2027-01-15T08:00:00Z",
            "asker": {"session": "GS-23", "issue": "example-org/app#23", "title": "Hub summary", "ticket": "Summarise the refreshed hub."},
            "asked": {"session": "GS-20", "issue": "example-org/app#20", "title": "Hub page", "state": "Split", "ticket": None, "pulls": []},
            "parts": [{"session": "GS-22", "issue": "example-org/app#22", "title": "Weekday refresh", "ghost": None, "state": "Queued", "asker": False, "pulls": []},
                      {"session": "GS-23", "issue": "example-org/app#23", "title": "Hub summary", "ghost": "builder", "state": "Writing", "asker": True, "pulls": []}],
            **changes}


class GhostAsks(Base):
    def setUp(self):
        super().setUp()
        self.asks, self.recorded, self.asked_model, self.status = [ask()], [], [], 200
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 64 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.said = {"kind": "answer", "text": "None yet: part 2 (app#22) is queued and has no pull request, so no commit holds it.", "refs": ["GS-22"]}

        def frontier(model, body):
            self.asked_model.append(json.dumps(body))
            return 200, json.dumps(self.said)
        self.frontier = frontier
        self.lead = self.make()

    def answer_store(self, method, path, body):
        if path.startswith("/v1/asks?") and method == "GET":
            return self.status, json.dumps({"schema": 1, "asks": self.asks}).encode(), "application/json"
        if path == "/v1/asks/answer" and method == "POST":
            self.recorded.append(json.loads(body))
            return 200, json.dumps({"schema": 1, "status": "answered" if self.recorded[-1]["kind"] == "answer" else "passed_on"}).encode(), "application/json"
        return 404, b"{}", "application/json"

    def test_it_answers_in_words_from_the_parts_it_was_shown_once(self):
        self.assertEqual(self.lead.ghost_asks.pass_once(), 1)
        self.assertEqual(self.recorded, [{"schema": 1, "message_id": MSG, "kind": "answer", "text": self.said["text"]}])
        self.assertIn("GS-22: PART 1 OF THE TICKET IT ASKED", self.asked_model[0])
        self.assertIn("(the asker's own)", self.asked_model[0])
        self.assertEqual((self.lead.ghost_asks.pass_once(), len(self.recorded)), (0, 1), "never twice")

    def test_an_answer_that_names_nothing_it_was_shown_is_never_sent(self):
        for refs in ([], ["GS-99"], ["GS-22", "app@abc"]):
            self.recorded.clear()
            self.lead = self.make()
            self.said = {**self.said, "refs": refs}
            self.assertEqual([self.lead.ghost_asks.pass_once() for _ in range(3)], [0, 0, 1], refs)
            self.assertEqual([r["kind"] for r in self.recorded], ["cannot"], "after three tries it is the coordinator's")

    def test_a_persons_question_goes_on_without_a_model(self):
        for words in ("May I skip the failing test for part 2?", "Which API secret should part 2 use?"):
            self.asks, self.lead = [ask(question=words)], self.make()
            self.recorded.clear()
            self.assertEqual(self.lead.ghost_asks.pass_once(), 1, words)
            self.assertEqual((self.recorded[0]["kind"], self.asked_model), ("cannot", []), words)

    def test_an_answer_that_would_widen_the_ticket_is_never_sent(self):
        self.said = {"kind": "answer", "text": "Go on and skip the failing test until part 2 has landed.", "refs": ["GS-22"]}
        self.lead.ghost_asks.pass_once()
        self.assertEqual(self.recorded[0]["kind"], "cannot")

    def test_a_store_from_before_this_is_no_error(self):
        self.status = 404
        self.assertEqual(self.lead.ghost_asks.pass_once(), 0)
        self.assertEqual(self.recorded, [])
