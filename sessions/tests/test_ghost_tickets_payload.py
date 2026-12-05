"""`ticket.filed` for a ticket a ghost filed (docs/tickets.md, "Tickets from
the ghosts"): the store takes who filed it and nothing else new."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402


class GhostTicketPayload(unittest.TestCase):
    def test_who_filed_it_is_metadata_the_store_takes(self):
        payload = {"source": "ghost", "request_id": "ghost/2000001/author/1", "ghost": "fandroid", "role": "coder", "seat": "author", "kind": "follow-up",
                   "depth": 2, "where": "github", "ref": "app#57", "outcome": "start", "rule": "start_alone.follow-up", "title": "A follow-up",
                   "repo": "app", "issue": 7, "ledger": "Ghost tickets"}
        self.assertEqual(S._payload("ticket.filed", payload), payload)

    def test_nothing_else_comes_with_it(self):
        with self.assertRaises(S.Invalid):
            S._payload("ticket.filed", {"source": "ghost", "why": "the text of the ticket"})
        with self.assertRaises(S.Invalid):
            S._payload("ticket.filed", {"source": "ghost", "depth": "two"})


if __name__ == "__main__":
    unittest.main()
