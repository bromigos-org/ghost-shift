"""The lead's moves on stopped tickets (lead/unsticking.py; docs/lead.md,
"Moving stopped work on"): the tickets from the feed's `for_unstick`, two
readings each, an `unstick` request when both name the same move, in the
shape the broker and the tick take; after one window of disagreement the
frontier's reading stands, so a stopped ticket always ends in a move. The
stand-in gateway and broker are the lead's tests' own (test_lead.py)."""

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
import unsticking  # noqa: E402

KEY = "unstick/app#12/20270115T06"


def ticket(**changes) -> dict:
    base = {"key": KEY, "card": "app#12", "class": "review_cap", "title": "Keep the parser's last line", "text": "The parser drops a file's last line.",
            "stop": "The reviewer has reviewed this ticket 6 times over all its attempts, which is the cap.",
            "findings": ["The pull request's description names the wrong test file."], "reviews": {"used": 6, "cap": 6}, "starts": 2,
            "writer": "claude", "moves": ["rule", "narrow", "drop"], "refiled": False,
            "task_card": "app#12", "task_hash": "a" * 32, "task_at": "2027-01-15T06:00:00Z"}
    base.update(changes)
    return base


def reading(move="rule", why="The finding is about the pull request's own text and every check is green; the code stands.", done="", title=""):
    return json.dumps({"move": move, "why": why, "done_when": done, "title": title})


class Unstick(T.Base):
    def test_narrow_snapshot_is_copied_by_serializer_not_the_model(self):
        answer = reading("narrow", done="The parser test for a file without a final newline passes.")
        self.local = lambda body: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        payload = json.loads(sent["body"])
        self.assertEqual({key: payload[key] for key in ("task_card", "task_hash", "task_at")},
                         {"task_card": "app#12", "task_hash": "a" * 32, "task_at": "2027-01-15T06:00:00Z"})
        forged = dict(json.loads(answer), task_hash="f" * 32, task_at="2099-01-01T00:00:00Z")
        self.assertIsNone(unsticking.parse_reading(json.dumps(forged), T.lead.strict_object, T.lead.text_ok, ticket()))
        from agentlib import groom, policy, unstick
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        self.assertEqual(policy.parse_request(sent)["decision"], "narrow")
        self.assertEqual(unstick.parse_body("narrow", sent["body"], groom.done_shape)[0]["task_hash"], "a" * 32)

    def test_old_feed_without_snapshot_cannot_request_a_narrowing(self):
        self.for_unstick = [ticket(task_hash=None)]
        answer = reading("narrow", done="The parser test for a file without a final newline passes.")
        self.local = lambda body: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])

    def setUp(self):
        self.for_unstick = [ticket()]
        self.pad = ""
        super().setUp()
        self.local = lambda body: (200, reading())
        self.frontier = lambda model, body: (200, reading(why="Only the description's wording is wrong; fix it in one run, the code stands."))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_unstick": self.for_unstick, **({"pad": self.pad} if self.pad else {})}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_both_agree_and_the_request_has_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["paths"]),
                         ("unstick", "unstick", KEY, "rule", "", []))
        self.assertEqual(json.loads(sent["body"])["why"], "Only the description's wording is wrong; fix it in one run, the code stands.",
                         "the frontier's words")
        import broker as broker_mod
        from agentlib import groom, policy, unstick
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "rule", "and the tick")
        self.assertEqual(unstick.parse_body("rule", sent["body"], groom.done_shape)[1], "", "and its words")
        self.assertEqual(self.lead.unsticking.pass_once(), 0, "read once a window")
        self.assertEqual(self.make().unsticking.waiting(), [], "a restart remembers it from the log")

    def test_disagreeing_readings_wait_then_the_frontier_stands(self):
        self.local = lambda body: (200, reading("drop", "Nothing narrower would pass; drop it and file the parser part alone.",
                                                "The parser test for a file without a final newline passes.", "Keep a file's last line"))
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual(self.taken, [], "the first window: nothing")
        self.for_unstick = [ticket(key="unstick/app#12/20270115T08")]
        self.lead.unsticking.pass_once()
        (sent,) = self.taken
        self.assertEqual(sent["decision"], "rule", "after one window of disagreement the frontier's move stands: never a person")

    def test_twelve_offered_six_read_a_pass(self):
        """EXAMPLE-1243: the feed offers twelve stopped tickets (4 until 3 Dec
        2026, with 47 blocked or stuck) and a pass reads six (2 until then)."""
        self.for_unstick = [ticket(key=f"unstick/app#{n}/20270115T06", card=f"app#{n}") for n in range(20, 32)]
        self.assertEqual(len(self.lead.unsticking.waiting()), 12)
        self.assertEqual(unsticking.MAX_PER_PASS, 6)
        self.assertEqual(self.lead.unsticking.pass_once(), 6)
        self.assertEqual(len(self.taken), 6)
        self.assertEqual(self.lead.unsticking.pass_once(), 6, "the next pass reads the other six")
        self.assertEqual(sorted(t["key"] for t in self.taken), sorted(e["key"] for e in self.for_unstick))
        self.assertEqual(self.lead.unsticking.pass_once(), 0)

    def test_a_feed_over_a_mebibyte_is_still_read(self):
        """The broker takes a feed of 1 MiB and serves it with `<>&@` and the
        backtick as six-byte escapes: the lead reads an answer that large,
        where until 3 Dec 2026 it took 1 MiB at most (EXAMPLE-1243)."""
        self.pad = "x" * (1536 * 1024)
        self.assertEqual([e["key"] for e in self.lead.unsticking.waiting()], [KEY])
        self.assertGreaterEqual(T.lead.MAX_FEED_ANSWER_BYTES, 6 * 1048576 + 1024)

    def test_answers_are_read_strictly(self):
        def parse(text, **over):
            return unsticking.parse_reading(text, T.lead.strict_object, T.lead.text_ok, ticket(**over))
        self.assertIsNotNone(parse(reading()))
        for bad in ('{"move": "rule"}', reading("hold"), reading("writer"), reading(why="too short"), reading("narrow"),
                    reading("drop", done="The parser test for a file without a final newline passes."),
                    reading(done="The parser test for a file without a final newline passes."), "not json"):
            self.assertIsNone(parse(bad), bad)
        self.assertIsNone(parse(reading(), moves=["drop"]), "a move the ticket does not allow")
        follow = parse(reading(done="The settings test for an empty name passes.", title="Check an empty name on settings"))
        self.assertEqual(follow["title"], "Check an empty name on settings", "a ruling may name a follow-up")

    def test_a_blocked_ticket_is_reshaped_narrow_first(self):
        """EXAMPLE-1243: for a ticket the agent could not do honestly, the
        prompt prefers `narrow` (the doable part, the rest its own ticket),
        `rule` only for a settled objection, `drop` only when no honest
        version is worth doing; once restarted, only narrow or drop."""
        with open(os.path.join(os.path.dirname(HERE), "prompts", "unstick.md"), encoding="utf-8") as handle:
            prompt = " ".join(handle.read().split())
        for words in ('the agent cannot do it honestly as asked', 'Prefer "narrow"', 'the rest named in "title" as its own ticket',
                      'Choose "rule" only when the agent\'s objection is already settled', 'Choose "drop" only when no honest version',
                      'its moves are only "narrow" or "drop"'):
            self.assertIn(words, prompt)
        blocked = ticket(**{"class": "blocked", "moves": ["narrow", "drop"], "stop": "The agent says this cannot be done honestly as asked."})
        self.for_unstick = [blocked]
        split = reading("narrow", "The line parser alone can be done honestly; the second parser is its own ticket.",
                        "The parser test for a file without a final newline passes.", "Add the second parser on its own")
        self.local = lambda body: (200, split)
        self.frontier = lambda model, body: (200, split)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["title"]), ("narrow", "Add the second parser on its own"))
        self.assertIsNone(unsticking.parse_reading(reading(), T.lead.strict_object, T.lead.text_ok, blocked), "no second ruling")


if __name__ == "__main__":
    unittest.main()
