"""The links the tick knows (scripts/agentlib/ticklinks.py; docs/sessions.md,
"Links"): a pull request implements its ticket, a ticket its
tracker item, from the tick's own events, each once, ids only."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import ticklinks  # noqa: E402


def event(kind, **payload):
    return {"type": kind, "payload": payload}


class LinksOf(unittest.TestCase):
    def test_a_pull_request_and_a_tracker_item(self):
        events = [event("pr.opened", repo="app", issue=7, pr=12, title="Fix the parser"),
                  event("ticket.filed", repo="app", issue=7, source="plane", ref="ACME-738"),
                  event("ticket.filed", repo="app", issue=8, source="linear", ref="ENG-21"),
                  event("pr.opened", repo="app", issue=7, pr=12)]
        self.assertEqual(ticklinks.links_of(events), [
            {"from": "pr:app#12", "to": "ticket:app#7", "kind": "implements"},
            {"from": "ticket:app#7", "to": "tracker:ACME-738", "kind": "implements"},
            {"from": "ticket:app#8", "to": "tracker:ENG-21", "kind": "implements"}])

    def test_what_is_not_a_link(self):
        events = [event("ticket.filed", repo="app", issue=9, source="lead", ref=None), event("ticket.filed", repo="app", issue=9, source="plane", ref="bad ref"),
                  event("pr.opened", repo="app", issue=None, pr=3), event("pr.opened", repo="a b", issue=1, pr=3), event("state.changed", repo="app", issue=1),
                  {"type": "pr.opened"}, "junk", event("pr.opened", repo="app", issue=1, pr=True)]
        self.assertEqual(ticklinks.links_of(events), [])

    def test_every_link_and_not_the_stores_first_hundred(self):
        events = [event("pr.opened", repo="app", issue=1, pr=n) for n in range(1, 150)]
        self.assertEqual(len(ticklinks.links_of(events)), 149)


if __name__ == "__main__":
    unittest.main()
