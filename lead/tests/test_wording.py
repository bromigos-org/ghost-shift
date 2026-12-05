"""The lead writes the missing "Done when" line of a tracker item
(lead/wording.py; docs/lead.md, "Grooming the backlog"): items from the
feed's `for_words`, one line each from the local model (the frontier when
its answer cannot be read), handed to the broker as a `words` request in
the shape the broker and the tick take. The stand-in gateway and broker are
the lead's tests' own (test_lead.py)."""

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
import wording  # noqa: E402

KEY = "plane/66666666-6666-4666-8666-000000000021"


def item(**changes) -> dict:
    base = {"key": KEY, "ref": "ACME-21", "repo": "app", "title": "Keep a file's last line", "what": "The parser drops a file's last line.",
            "why": "People lose data.", "if_accepted": "A ghost fixes the parser.", "details": "src/parser.py reads the file."}
    base.update(changes)
    return base


def line(text="a test reads a file without a final newline and gets every line."):
    return json.dumps({"done_when": text})


class Words(T.Base):
    def setUp(self):
        self.for_words = [item()]
        super().setUp()
        self.local = lambda body: (200, line())
        self.frontier = lambda model, body: (200, line("the frontier's line: a test passes for the last line."))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_words": self.for_words}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_the_line_goes_to_the_broker_in_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.wording.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["paths"], sent["size"]),
                         ("words", "words", KEY, "done_when", "", [], 1))
        self.assertEqual(sent["body"], "a test reads a file without a final newline and gets every line.")
        import broker as broker_mod
        from agentlib import policy
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["key"], KEY, "and the tick")
        self.assertEqual(self.lead.wording.pass_once(), 0, "written once")
        self.assertEqual(self.make().wording.waiting(), [], "a restart remembers it from the log")

    def test_listed_again_after_a_broker_restart_it_is_sent_again_boundedly(self):
        """The broker restarted without its state file and forgot the
        request: the tick lists the item again (it lists only items no
        request waits for), and an hour on the lead sends a line again, at
        most MAX_SENDS in all, remembered across its own restart."""
        self.assertEqual(self.lead.wording.pass_once(), 1)
        start = self.lead.wording.clock()
        self.assertEqual(self.lead.wording.pass_once(), 0, "listed again at once: the tick's feed is older than the send")
        for n in range(1, wording.MAX_SENDS):
            self.lead.wording.clock = lambda n=n: start + n * wording.RESEND_SECONDS
            self.assertEqual(self.lead.wording.pass_once(), 1, f"send {n + 1}")
        self.lead.wording.clock = lambda: start + 10 * wording.RESEND_SECONDS
        self.assertEqual(self.lead.wording.pass_once(), 0, "never more than MAX_SENDS")
        self.assertEqual([s["key"] for s in self.taken], [KEY] * wording.MAX_SENDS)
        self.assertEqual(len({s["request_id"] for s in self.taken}), wording.MAX_SENDS, "each a request of its own")
        later = self.make()
        later.wording.clock = lambda: start + 10 * wording.RESEND_SECONDS
        self.assertEqual(later.wording.waiting(), [], "the count comes back from the log")

    def test_the_frontier_when_the_local_answer_cannot_be_read(self):
        self.local = lambda body: (200, "Sure! Done when it works.")
        self.lead.wording.pass_once()
        self.assertEqual(self.taken[-1]["body"], "the frontier's line: a test passes for the last line.")

    def test_answers_are_read_strictly(self):
        def parse(text):
            return wording.parse_line(text, T.lead.strict_object, T.lead.text_ok)
        self.assertEqual(parse(line("Done when: the page lists every call.")), "the page lists every call.")
        for bad in ('{"done_when": "short"}', '{"done_when": "x", "more": 1}', "not json", line("two\nlines of text here to be long")):
            self.assertIsNone(parse(bad), bad)


if __name__ == "__main__":
    unittest.main()
