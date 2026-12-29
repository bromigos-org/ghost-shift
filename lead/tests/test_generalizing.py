"""The lead writes a public ticket in general words for a held item (lead/generalizing.py; docs/security.md, "What may reach
a public repository"). The stand-in gateway and broker are the lead's tests' own (test_lead.py)."""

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
import generalizing  # noqa: E402
import lead  # noqa: E402
from agentlib import generalwords  # noqa: E402

KEY = "plane/66666666-6666-4666-8666-000000000021"
NEW = {"title": "Give up cleanly when no connection is free", "what": "A request that finds every connection taken keeps trying and makes things worse. It should fail once.",
       "done_when": "A test takes every connection, sends one request, and sees one clear failure."}


def item(**changes) -> dict:
    return {"key": KEY, "ref": "ACME-21", "repo": "site", "title": "The checkout at Brightwater timed out", "what": "The log has 14 timeouts on harbor-7.",
            "why": "Orders are lost.", "if_accepted": "", "details": "Pool exhausted after a wait.", **changes}


class General(T.Base):
    def setUp(self):
        self.for_general = [item()]
        super().setUp()
        self.asked, self.checked, self.planted, self.finds = [], [], [], "yes"
        self.says, self.verdict = [NEW], "no"
        self.local = self.write
        self.frontier = self.check

    def write(self, body):
        self.asked.append(json.dumps(body))
        said = self.says[min(len(self.asked), len(self.says)) - 1]
        return (200, said if isinstance(said, str) else json.dumps(said))

    def check(self, model, body):
        if "Marlowe" in json.dumps(body):
            self.planted.append(model)
            return 200, json.dumps({"from_private": self.finds, "why": "A customer is named."})
        self.checked.append((model, json.dumps(body)))
        return 200, json.dumps({"from_private": self.verdict, "why": "Only the code is needed."})

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_general": self.for_general}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def once(self):
        return self.lead.generalizing.pass_once()

    def test_a_clear_no_sends_the_new_text_in_the_shape_the_tick_takes(self):
        self.assertEqual(self.once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"]), ("words", "words", KEY, "general", ""))
        self.assertEqual(json.loads(sent["body"]), NEW)
        self.assertNotIn("Brightwater", json.dumps(sent), "nothing of the held text goes along")
        import broker as broker_mod
        from agentlib import policy
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "general", "and the tick")
        ((model, body),) = self.checked
        self.assertEqual(model, "gpt-6.2-sol", "another company's model than the writer's")
        for words in ("Brightwater", NEW["title"], "site"):
            self.assertIn(words, body, "it reads both texts")
        self.assertEqual(self.once(), 0, "not again within the hours")

    def test_anything_but_a_clear_no_leaves_it_where_it_is(self):
        for verdict in ("yes", "unsure", "No.", None):
            self.verdict = verdict
            self.for_general = [item(why=f"Orders are lost: {verdict}.")]
            self.assertEqual((self.once(), self.taken), (0, []), verdict)
        self.assertEqual(len(self.checked), 4)

    def test_a_no_counts_only_from_a_model_that_caught_the_planted_name(self):
        held, new = generalizing.PLANTED
        self.assertEqual(generalwords.problem(new, generalizing.held_text(held), held["repo"]), "", "code finds nothing in it")
        self.assertEqual(generalwords.parse(new), new)
        now = [self.lead.generalizing.clock()]
        self.lead.generalizing.clock = lambda: now[0]
        for said in ("no", "No."):
            self.lead.generalizing._planted.clear()
            self.finds, self.for_general = said, [item(why=f"Orders are lost: {said}")]
            self.assertEqual((self.once(), self.taken), (0, []), said)
        self.for_general = [item(why="Another.")]
        self.assertEqual((self.once(), self.taken, len(self.planted)), (0, [], 2), "not believed again that day, nor asked again")
        now[0] += 86400
        self.finds, self.for_general = "unsure", [item(why="The next day.")]
        self.assertEqual((self.once(), len(self.planted)), (1, 3))
        self.for_general = [item(why="And another.")]
        self.assertEqual((self.once(), len(self.planted)), (1, 3), "caught: believed for the day")

    def test_the_planted_pair_read_by_another_model_says_nothing_of_the_first(self):
        first, gateway = self.lead.gateway.answered, self.lead.gateway
        gateway.answered = lambda: ("another", "claude-opus-5-6") if self.planted else first()
        self.assertEqual((self.once(), self.taken, len(self.planted)), (0, [], 1))
        self.assertEqual(self.lead.generalizing._planted, {})
        del gateway.answered

    def test_the_planted_pair_costs_nothing_until_a_no_would_count(self):
        self.verdict = "yes"
        self.assertEqual((self.once(), self.planted), (0, []))

    def test_what_code_finds_is_written_once_more_and_never_compared(self):
        dirty = dict(NEW, what=NEW["what"] + " It failed 14 times.")
        self.says = [dirty, NEW]
        self.assertEqual(self.once(), 1)
        self.assertEqual(len(self.asked), 2)
        self.assertIn("it has a number", self.asked[1])
        self.asked, self.says, self.for_general = [], [dict(NEW, title="Brightwater gives up cleanly"), dict(NEW, what="It should stop when the pool exhausted after a wait is empty again.")], [item(why="Named.")]
        self.once()
        self.assertIn("it has a name the held ticket has: brightwater", self.asked[1], "the writer is told the word")
        with open(self.settings.log_path) as log:
            self.assertNotIn("rightwater", log.read(), "the log is not")
        self.asked, self.checked, self.says = [], [], [dirty]
        self.for_general = [item(why="Another.")]
        self.assertEqual((self.once(), len(self.asked), self.checked), (0, 2, []))

    def test_only_another_family_is_asked_and_a_secret_is_never_sent(self):
        self.lead = self.make(lead.parse_settings(json.dumps(self.settings_dict(local_model="gpt-5.6-local", frontier_models=["gpt-6.2-sol", "claude-opus-5-6"]))))
        self.assertEqual(self.once(), 1)
        self.assertEqual([model for model, _body in self.checked], ["claude-opus-5-6"], "the writer's own family is not asked")
        self.for_general, self.asked = [item(why="Another.")], []
        self.says = [dict(NEW, what=NEW["what"] + " The password: correcthorsebatterystaple opens it.")]
        self.assertEqual(self.once(), 0)
        self.assertIn("looks like a secret", self.asked[1])

    def test_a_ticket_that_cannot_be_said_in_general_words_stays(self):
        self.says = [dict.fromkeys(NEW, "")]
        self.assertEqual((self.once(), len(self.asked), self.checked, self.taken), (0, 1, [], []))

    def test_without_a_second_company_nothing_is_written(self):
        self.lead.gateway.other_family_has_room = lambda purpose: False
        self.assertEqual((self.once(), self.asked), (0, []), "it waits, and costs nothing")
        del self.lead.gateway.other_family_has_room
        self.reported_model = lambda model: "hive"          # the gateway served the writer's own model under another name
        self.assertEqual((self.once(), self.taken), (0, []))
        self.reported_model = lambda model: model
        self.assertEqual(self.once(), 1, "that was no try")

    def test_the_same_text_is_tried_three_times_hours_apart_over_a_restart(self):
        self.verdict, start = "unsure", self.lead.generalizing.clock()
        for n in range(5):
            self.lead = self.make()
            self.lead.generalizing.clock = lambda n=n: start + n * generalizing.RETRY_SECONDS
            self.once()
            self.once()
        self.assertEqual(len(self.checked), generalizing.MAX_TRIES)
        self.for_general = [item(what="The words changed.")]
        self.once()
        self.assertEqual(len(self.checked), generalizing.MAX_TRIES + 1, "another text is another question")

    def test_a_broker_that_does_not_take_it_uses_up_no_try(self):
        start, self.broker_status = self.lead.generalizing.clock(), 400          # one from before `general`
        for n in range(4):
            self.lead.generalizing.clock = lambda n=n: start + n * generalizing.RETRY_SECONDS
            self.assertEqual((self.once(), self.once()), (0, 0))
        self.assertEqual(len(self.checked), 4, "once in the hours each time, and still not given up")
        self.broker_status = 200
        self.lead = self.make()
        self.assertEqual(self.once(), 1)

    def test_an_entry_without_a_repository_is_none(self):
        self.for_general = [item(repo=""), item(key="ghost/1/author/1"), "x"]
        self.assertEqual(self.lead.generalizing.waiting(), [])


if __name__ == "__main__":
    unittest.main()
