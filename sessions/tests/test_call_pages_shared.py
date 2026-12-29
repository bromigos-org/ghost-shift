"""What a founders' call makes is shared with the company by default
(docs/pages.md, "Sharing"; control#2048).

Every page a call made (VECTOR's from the desk in the call, a founder's with
the call as its home) shows in "Shared with you" for everyone who may open
it, without anyone pressing Share; never past who may open it, never
outside the company. The database tests need a Postgres (SESSIONS_TEST_DSN);
the rule that merges the lists runs without one."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from test_pages import READ, page_body  # noqa: E402
from test_sessions import COFOUNDER, DSN, MEMBER, OWNER, fleet_event  # noqa: E402


def at(day: int) -> datetime:
    return datetime(2026, 12, day, 12, 0, tzinfo=timezone.utc)


class MergeRuleTest(unittest.TestCase):
    """`pages.shared_rows`: the hand-shared list and a call's pages, as one."""

    def explicit(self, pid, kind="company", target=None, day=1, audience="members", title="Hand shared"):
        return (pid, kind, target, at(day), title, audience)

    def called(self, pid, call="2026-12-07", day=1, audience="members", title="A call's page"):
        return (pid, call, at(day), title, audience)

    def test_a_calls_page_is_listed_with_its_call_without_a_share(self):
        out = P.shared_rows([], [self.called("pg_a", day=7)], "sub", "owner", lambda line: set())
        self.assertEqual(out, [{"page_id": "pg_a", "title": "A call's page", "with": "call", "line": None, "call": "2026-12-07",
                                "at": "2026-12-07T12:00:00Z"}])

    def test_never_past_who_may_open_it(self):
        out = P.shared_rows([], [self.called("pg_owners", audience="owners")], "sub", "member", lambda line: set())
        self.assertEqual(out, [])
        self.assertEqual([x["page_id"] for x in P.shared_rows([], [self.called("pg_owners", audience="owners")], "sub", "owner",
                                                               lambda line: set())], ["pg_owners"])

    def test_a_hand_share_of_the_same_page_is_listed_once_as_the_person_shared_it(self):
        out = P.shared_rows([self.explicit("pg_a", day=8)], [self.called("pg_a", day=7)], "sub", "owner", lambda line: set())
        self.assertEqual([(x["page_id"], x["with"]) for x in out], [("pg_a", "company")])

    def test_the_latest_first_across_both_lists(self):
        out = P.shared_rows([self.explicit("pg_b", day=5)], [self.called("pg_a", day=7), self.called("pg_c", day=3)], "sub", "owner",
                            lambda line: set())
        self.assertEqual([x["page_id"] for x in out], ["pg_a", "pg_b", "pg_c"])

    def test_a_named_share_is_still_only_its_peoples(self):
        out = P.shared_rows([self.explicit("pg_b", kind="person", target="other")], [], "sub", "owner", lambda line: set())
        self.assertEqual(out, [])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class CallPagesSharedTest(T.DatabaseCase):
    """A replayed call: VECTOR makes its pages from the desk, a founder adds
    the call's notes; the other founder opens each one, nobody shared it."""

    send, writer_call = TP.PagesTest.send, TP.PagesTest.writer_call

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.desk_anchor = "github:42#9102"
        status, answer = cls.post(cls, [fleet_event(key="9102/1", anchor=cls.desk_anchor)])
        assert status == 200, answer

    def shared(self, sub):
        status, answer = self.send("GET", "/v1/t/bromigos/pages/shared-with-me", sub=sub, scp=READ)
        self.assertEqual(status, 200, answer)
        return {p["page_id"]: p for p in answer["pages"]}

    def test_a_second_founder_opens_every_page_the_call_made_without_a_share(self):
        date = "2026-12-07"
        note = [{"id": "why", "kind": "note", "title": "Outcomes", "options": {"text": "What we decided."}}]
        status, made = self.writer_call("/v1/ghost/page", {**page_body(0, name="call-dossier", title="Call dossier", widgets=note),
                                                           "key": "call-dossier-1", "by": "vector", "call": date})
        self.assertEqual(status, 200, made)
        dossier = made["page_id"]
        status, made = self.send("POST", "/v1/t/bromigos/pages", page_body(2048, name="call-notes", title="Call notes", widgets=note,
                                                                         home={"kind": "call", "ref": date}))
        self.assertEqual(status, 200, made)
        notes = made["page_id"]
        status, made = self.send("POST", "/v1/t/bromigos/pages", page_body(2049, name="call-pay", title="Founders' pay", widgets=note, audience="owners",
                                                                         home={"kind": "call", "ref": date}))
        self.assertEqual(status, 200, made)
        owners_page = made["page_id"]
        elsewhere = self.send("POST", "/v1/t/bromigos/pages", page_body(2050, name="no-call", title="Not from a call", widgets=note))[1]["page_id"]
        shares_before = self.send("GET", "/v1/t/bromigos/page-shares", scp=READ)[1]["shares"]

        listed = self.shared(COFOUNDER)
        for pid in (dossier, notes, owners_page):
            self.assertIn(pid, listed, "every page the call made is the other founder's without a share")
            self.assertEqual((listed[pid]["with"], listed[pid]["call"]), ("call", date))
            self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{pid}", sub=COFOUNDER, scp=READ)[0], 200, "and it opens")
        self.assertNotIn(elsewhere, listed, "a page of no call is shared by a person, as before")
        # The founder who made the notes sees VECTOR's dossier too.
        self.assertIn(dossier, self.shared(OWNER))

        # Never past who may open it: a member gets the members' pages, not the owners'.
        mine = self.shared(MEMBER)
        self.assertIn(dossier, mine)
        self.assertIn(notes, mine)
        self.assertNotIn(owners_page, mine)

        # Nothing goes outside, and no share is recorded on anyone's behalf.
        shares_after = self.send("GET", "/v1/t/bromigos/page-shares", scp=READ)[1]["shares"]
        self.assertEqual(len(shares_after), len(shares_before))

        # A deleted page of the call leaves the list.
        self.assertEqual(self.send("POST", f"/v1/t/bromigos/pages/{notes}/delete", {"schema": 1})[0], 200)
        self.assertNotIn(notes, self.shared(COFOUNDER))


if __name__ == "__main__":
    unittest.main()
