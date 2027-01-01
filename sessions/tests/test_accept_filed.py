"""A ticket VECTOR's seat files with its own yes (docs/lead.md, "Accepted when it is filed"; docs/sessions.md, "The seat's
tracker writes"): what is missing is said at once and nothing is filed, and what is filed has its choice queued for the tick.
Until 2026-12-27 a missing `repo:` label was found by the tick, half an hour later. What a filing lacks needs no database; the
routes need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import seattracker as W  # noqa: E402
import test_choices as C  # noqa: E402
import test_seat_tracker as ST  # noqa: E402
import test_tracker as TT  # noqa: E402
from test_sessions import DSN  # noqa: E402

TEXT = "Why: The list names one ticket twice.\n\nDone when: The list names each ticket once.\n\nSize: small"
FILE = {"schema": 1, "key": ST.KEY, "op": "file", "title": "The list names a ticket twice", "text": TEXT, "labels": ["repo:agents"], "accept": True}


class Gaps(unittest.TestCase):
    def gaps(self, **over):
        return W.filing_gaps({**{k: FILE[k] for k in ("title", "text", "labels")}, **over}, {"repo:agents", "repo:site"})

    def test_a_whole_ticket_lacks_nothing(self):
        for text in (TEXT, "## Why\nIt is slow.\n\n## Done when\n- The page opens in a second.", "It is slow.\n**Done when:**\n\nThe page opens in a second."):
            self.assertEqual(self.gaps(text=text), [], text)

    def test_each_lack_is_one_sentence_that_says_what_to_do(self):
        for over, words in ((dict(labels=[]), "needs one `repo:` label"), (dict(labels=["docs"]), "(repo:agents, repo:site)"),
                            (dict(labels=["repo:agents", "repo:site"]), "only one `repo:` label"), (dict(labels=["repo:agent"]), "No ticket here has the label `repo:agent` yet"),
                            (dict(text="Why: it is slow."), 'needs a "Done when"'), (dict(text="Why: it is slow.\nDone when:\n\n"), 'needs a "Done when"'),
                            (dict(text=TEXT + "\n\nFile: .github/workflows/ci.yml"), "names a workflow file (.github/workflows/ci.yml)"),
                            (dict(title="Buy a second server"), "By its words it is about"), (dict(title="Rotate the API key of the mail account"), "By its words it is about"),
                            (dict(title="Raise the daily caps of the reviewer"), "By its words it would change the engine's own guards")):
            found = self.gaps(**over)
            self.assertEqual(len(found), 1, (over, found))
            self.assertIn(words, found[0])

    def test_the_yes_is_a_yes_or_a_no_and_a_filings_alone(self):
        self.assertIs(W.check_write(FILE)["accept"], True)
        self.assertNotIn("accept", W.check_write({k: v for k, v in FILE.items() if k != "accept"}))
        self.assertIsNone(W.check_write({**FILE, "accept": "yes"}))
        self.assertIsNone(W.check_write({"schema": 1, "key": ST.KEY, "op": "label", "ref": "ACME-8", "label": "docs", "accept": True}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Routes(ST.SeatRoutes):
    def setUp(self):
        super().setUp()
        self.receipts(self.roadmap(pass_="pass-2", extra=[TT.item("55555555-5555-4555-8555-555555555551", "ACME-50", "An older one", "completed", labels=["repo:agents"], pass_="pass-2")]))
        with self.connect() as conn:
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("DELETE FROM choice WHERE tenant_id = %s", (self.bromigos.id,))

    def queued(self):
        status, page = self.broker("POST", "/v1/choices", {"after": 0})
        self.assertEqual(status, 200, page)
        return page["choices"]

    def file(self, result, **over):
        thread, seen = self.answering({"status": "ok", "data": result})
        answer = self.ask({**FILE, **over})
        thread.join(5)
        return *answer, seen

    def test_it_is_filed_and_its_yes_queued_for_the_tick_once(self):
        made = {"result": "created", "ref": "ACME-61", "url": "https://plane.example/x", "project": "ACME"}
        status, answer, seen = self.file(made)
        self.assertEqual((status, answer["accepted"], answer["missing"], answer["data"]["ref"]), (200, True, [], "ACME-61"), answer)
        self.assertNotIn("accept", seen[0]["args"], "the broker files as ever")
        (choice,) = self.queued()
        self.assertEqual((choice["choice"], choice["target"], choice["detail"]["filed"], choice["detail"]["by"]), ("accept", "ACME-61", True, "coordinator"))
        status, answer, _seen = self.file({**made, "result": "present"})
        self.assertEqual((status, answer["accepted"], len(self.queued())), (200, True, 1), "sent again: the same filing, the same yes")
        self.assertIn(("accepted", "ACME-61"), [(f.get("decision"), f.get("ref")) for f in self.lines()])

    def test_with_something_missing_nothing_is_filed(self):
        self.broker("GET", "/v1/seat/writes?wait=0")
        status, answer = self.ask({**FILE, "labels": [], "text": "Why: it is slow."})
        self.assertEqual((status, answer["error"]["code"], len(answer["missing"])), (422, "not_ready", 2), answer)
        self.assertIn("nothing was filed", answer["error"]["message"])
        self.assertIn("repo:agents", answer["error"]["message"], "names the ones there are")
        self.assertEqual((self.broker("GET", "/v1/seat/writes?wait=0")[1]["writes"], self.queued()), ([], []))

    def test_without_the_yes_it_is_filed_as_before_and_told_what_it_lacks(self):
        status, answer, _seen = self.file({"result": "created", "ref": "ACME-62", "url": "https://plane.example/x"}, accept=False, labels=[])
        self.assertEqual((status, len(answer["missing"]), "accepted" in answer, self.queued()), (200, 1, False, []), answer)

    def test_a_filing_sent_again_later_is_held_to_what_its_card_says(self):
        for ref, words in (("ACME-50", False), ("ACME-7", False), ("ACME-8", True)):         # closed; at work; open, and nobody has read it
            status, answer, _seen = self.file({"result": "present", "ref": ref}, key=f"{ref[-1]}" * 32)
            self.assertEqual((status, answer["accepted"], "not_accepted" in answer), (200, words, not words), ref)


if __name__ == "__main__":
    unittest.main()
