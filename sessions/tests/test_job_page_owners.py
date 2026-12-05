"""An owners-only job's own page (docs/pages.md, "A job's own page"): a run of a job whose standing session is the
owners' (`audience: owners`, docs/schedules.md "Owners only") keeps its page for owners, and its owners-only reads
(admin.money) read on it rather than `not_allowed`. Any other run's page stays a members' page, and an owners' page
stays out of its reach. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_overview as TO  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, MEMBER, fleet_event  # noqa: E402

MONEY = [{"id": "mrr", "kind": "number", "title": "Revenue a day", "source": {"name": "admin.money"}, "map": {"select": "days", "value": "revenue"}},
         {"id": "note", "kind": "note", "title": "This week", "options": {"text": "Margins held."}}]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OwnersJobPage(T.DatabaseCase):
    send, writer_call, readings = TP.PagesTest.send, TP.PagesTest.writer_call, TP.PagesTest.readings

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        cls.desk_anchor = "github:42#9103"
        status, answer = cls.post(cls, [fleet_event(key="9103/1", anchor=cls.desk_anchor)])
        assert status == 200, answer
        cls.owners_anchor, cls.members_anchor = "github:42#9101", "github:42#9102"
        for n, anchor in ((9101, cls.owners_anchor), (9102, cls.members_anchor)):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=anchor)])
            assert status == 200, answer
        # The owners-only job's standing session, as the catalog marks it (overview.py, `schedule.*`).
        with cls.store.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s",
                         (cls.bromigos.id, ids.session_id(cls.bromigos.id, cls.owners_anchor)))

    def job_save(self, anchor, n, audience):
        body = {**TP.page_body(n, name="money-week", widgets=MONEY), "by": "ghost", "audience": audience}
        return self.writer_call("/v1/ghost/page", body, anchor=anchor, run="77.1", as_="ghost")

    def test_an_owners_only_jobs_page_is_for_owners_and_reads_its_owners_sources(self):
        self.readings([], registry=TP.REGISTRY)
        status, made = self.job_save(self.owners_anchor, 1, "owners")
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        # Its next run writes the next version of the same owners' page.
        status, again = self.job_save(self.owners_anchor, 2, "owners")
        self.assertEqual((status, again["page_id"]), (200, pid), again)
        # The run reads it back as its owners would: the owners' source is not refused.
        status, live = self.writer_call("/v1/ghost/page/live", {"page": pid}, anchor=self.owners_anchor, run="77.1", as_="ghost")
        self.assertEqual((status, live["page"]["audience"]), (200, "owners"), live)
        mrr = next(w for w in live["widgets"] if w["id"] == "mrr")
        self.assertNotEqual(mrr["reading"]["state"], "not_allowed", mrr["reading"])
        # An owner opens it; a member never finds it.
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{pid}/live")[0], 200)
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", sub=MEMBER)[0], 404)

    def test_any_other_runs_page_stays_the_members(self):
        self.readings([], registry=TP.REGISTRY)
        status, refused = self.job_save(self.members_anchor, 3, "owners")
        self.assertEqual(status, 403, "a job members can see keeps no owners' page")
        status, refused = self.job_save(self.members_anchor, 4, "members")
        self.assertEqual((status, refused["error"]["message"]), (400, "widget_mrr_source_is_for_owners_only"), refused)
        # VECTOR's desk still makes no page for owners.
        body = {**TP.page_body(5, name="desk-money", widgets=MONEY), "by": "vector", "audience": "owners"}
        self.assertEqual(self.writer_call("/v1/ghost/page", body)[0], 403)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OwnersJobPageFromTheCatalog(T.DatabaseCase):
    """The same, end to end from the catalog: the job's record names its page's session (its own issue's, where
    the run's grant is), and the store marks that session the owners' with the job's own. Without it, or for a
    members' job, the issue's session stays the members' and the page for owners is refused."""
    send, writer_call, readings = TP.PagesTest.send, TP.PagesTest.writer_call, TP.PagesTest.readings
    desk_anchor = "github:42#9203"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]

    def open_issue(self, n):
        # The tick opens the run's session when it starts the run (sessions.py, transcript_append).
        status, answer = self.post([fleet_event(key=f"{n}/1", anchor=f"github:42#{n}")])
        self.assertEqual(status, 200, answer)
        return f"github:42#{n}"

    def catalog(self, job_id, **payload):
        status, answer = self.post([TO.job(job_id, "mon 09:00", **payload)])
        self.assertEqual(status, 200, answer)
        return answer["receipts"][0]

    def audience(self, anchor):
        with self.store.pool.connection() as conn:
            row = conn.execute("SELECT audience FROM session WHERE tenant_id = %s AND id = %s",
                               (self.bromigos.id, ids.session_id(self.bromigos.id, anchor))).fetchone()
        return row[0] if row else None

    def job_save(self, anchor, n, audience="owners"):
        body = {**TP.page_body(n, name="money-week", widgets=MONEY), "by": "ghost", "audience": audience}
        return self.writer_call("/v1/ghost/page", body, anchor=anchor, run="78.1", as_="ghost")

    def test_the_catalog_marks_the_issue_session_and_the_page_is_saved_and_read_back(self):
        self.readings([], registry=TP.REGISTRY)
        anchor = self.open_issue(9201)
        self.assertEqual(self.job_save(anchor, 11)[0], 403, "before the catalog names it, the issue's session is the members'")
        receipt = self.catalog("money-week", audience="owners", page=True, page_session=anchor)
        self.assertEqual(receipt["status"], "appended", receipt)
        self.assertEqual((self.audience("schedule:money-week"), self.audience(anchor)), ("owners", "owners"))
        status, made = self.job_save(anchor, 12)
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        self.assertEqual(S.pages.ghost_role(self.store, self.bromigos, pid, ids.session_id(self.bromigos.id, anchor)), "owner")
        self.assertEqual(S.pages.ghost_role(self.store, self.bromigos, pid, ids.session_id(self.bromigos.id, "github:42#9203")), "ghost")
        status, live = self.writer_call("/v1/ghost/page/live", {"page": pid}, anchor=anchor, run="78.1", as_="ghost")
        self.assertEqual((status, live["page"]["audience"]), (200, "owners"), live)
        mrr = next(w for w in live["widgets"] if w["id"] == "mrr")
        self.assertNotEqual(mrr["reading"]["state"], "not_allowed", mrr["reading"])
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", sub=MEMBER)[0], 404)
        # The same record next tick: nothing written, the mark stays.
        self.assertEqual(self.catalog("money-week", audience="owners", page=True, page_session=anchor)["status"], "unchanged")
        self.assertEqual(self.audience(anchor), "owners")

    def test_the_store_says_what_it_did_with_a_page_session(self):
        """One log line per page session a catalog record names (ids only): marked, already, not open
        yet, or none named for an owners-only page job, so a refused page is never a silent mystery."""
        self.readings([], registry=TP.REGISTRY)
        anchor = self.open_issue(9231)
        start = len(self.logs)
        self.assertEqual(self.catalog("money-said", audience="owners", page=True, page_session=anchor)["status"], "appended")
        said = [f for f in self.logs[start:] if f.get("event") == "schedule_page_session"]
        self.assertEqual(said, [{"event": "schedule_page_session", "tenant": "bromigos", "job": "money-said", "page_session": anchor,
                                 "session": ids.session_id(self.bromigos.id, anchor), "result": "marked"}])
        start = len(self.logs)
        self.catalog("money-said", audience="owners", page=True, page_session=anchor, title="Money said again")
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["already"])
        start = len(self.logs)
        self.catalog("money-later-said", audience="owners", page=True, page_session="github:42#9232")
        # No session yet: said `not_open`, then the store opens it the owners' (`opened`).
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["not_open", "opened"])
        start = len(self.logs)
        self.catalog("money-unnamed", audience="owners", page=True)
        self.assertEqual([(f["result"], f["page_session"]) for f in self.logs[start:] if f.get("event") == "schedule_page_session"],
                         [("none_named", None)])
        start = len(self.logs)
        self.catalog("money-members-said", page=True)
        self.assertEqual([f for f in self.logs[start:] if f.get("event") == "schedule_page_session"], [], "a members' job says nothing")

    def test_the_record_first_sent_before_its_session_exists_marks_it_on_a_later_tick(self):
        """EXAMPLECO's money-check (2026-12-03): the record naming the page session arrives before the session is
        there; every later tick sends it again, identical, and the store answers `unchanged`. The marking runs
        on that unchanged record too, so the session ends the owners' with no change to the record."""
        self.readings([], registry=TP.REGISTRY)
        anchor = "github:42#9241"
        start = len(self.logs)
        self.assertEqual(self.catalog("money-first", audience="owners", page=True, page_session=anchor)["status"], "appended")
        self.assertEqual(self.audience(anchor), "owners", "no session yet: the store opens it the owners'")
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["not_open", "opened"])
        self.open_issue(9241)
        # Whatever opened it as the members' (a store from before the catalog named it, a path that did not ask):
        with self.store.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE session SET audience = 'members' WHERE tenant_id = %s AND id = %s",
                         (self.bromigos.id, ids.session_id(self.bromigos.id, anchor)))
        self.assertEqual(self.audience(anchor), "members")
        self.assertEqual(self.job_save(anchor, 41)[0], 403, "refused while the session is the members'")
        start = len(self.logs)
        self.assertEqual(self.catalog("money-first", audience="owners", page=True, page_session=anchor)["status"], "unchanged")
        self.assertEqual(self.audience(anchor), "owners", "the identical record marks it")
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["marked"])
        self.assertEqual(self.job_save(anchor, 42)[0], 200)
        # The tick after: nothing to do, said all the same.
        start = len(self.logs)
        self.assertEqual(self.catalog("money-first", audience="owners", page=True, page_session=anchor)["status"], "unchanged")
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["already"])

    def test_a_page_session_no_event_opened_is_opened_by_the_store_as_the_owners(self):
        """EXAMPLECO's money-check (2026-12-03, `not_open`): nothing ever opened a session on the job's issue, so
        there was no row to mark and every page save was refused. The store opens it itself, the owners'."""
        self.readings([], registry=TP.REGISTRY)
        anchor = "github:42#9251"
        start = len(self.logs)
        self.assertEqual(self.catalog("money-never-opened", audience="owners", page=True, page_session=anchor)["status"], "appended")
        said = [f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"]
        self.assertEqual(said, ["not_open", "opened"])
        self.assertEqual(self.audience(anchor), "owners")
        status, made = self.job_save(anchor, 51)
        self.assertEqual(status, 200, made)
        status, live = self.writer_call("/v1/ghost/page/live", {"page": made["page_id"]}, anchor=anchor, run="78.1", as_="ghost")
        self.assertEqual((status, live["page"]["audience"]), (200, "owners"), live)
        # The tick after: the record is unchanged, the session is there and the owners'.
        start = len(self.logs)
        self.assertEqual(self.catalog("money-never-opened", audience="owners", page=True, page_session=anchor)["status"], "unchanged")
        self.assertEqual([f["result"] for f in self.logs[start:] if f.get("event") == "schedule_page_session"], ["already"])

    def test_an_anchor_no_owners_job_names_is_never_opened_or_let_in(self):
        self.readings([], registry=TP.REGISTRY)
        anchor = "github:42#9261"
        self.catalog("members-page-job", page=True)
        self.assertIsNone(self.audience(anchor), "the store opens nothing for a members' job")
        self.assertEqual(self.job_save(anchor, 61)[0], 403, "an anchor no owners-only job names keeps its refusal")

    def test_a_session_opened_after_the_catalog_named_it_opens_as_the_owners(self):
        self.readings([], registry=TP.REGISTRY)
        anchor = "github:42#9204"
        self.assertEqual(self.catalog("money-later", audience="owners", page=True, page_session=anchor)["status"], "appended")
        self.assertEqual(self.audience(anchor), "owners", "opened by the store the owners'")
        self.open_issue(9204)
        self.assertEqual(self.audience(anchor), "owners")
        self.assertEqual(self.job_save(anchor, 13)[0], 200)

    def test_without_it_or_for_a_members_job_the_page_for_owners_is_refused(self):
        self.readings([], registry=TP.REGISTRY)
        bare = self.open_issue(9205)
        self.assertEqual(self.catalog("money-bare", audience="owners", page=True)["status"], "appended")
        self.assertEqual((self.audience("schedule:money-bare"), self.audience(bare)), ("owners", "members"))
        status, refused = self.job_save(bare, 14)
        self.assertEqual((status, refused["error"]["message"]), (403, "a page for owners is made by an owner"), refused)
        members = self.open_issue(9206)
        receipt = self.catalog("money-members", page=True, page_session=members)
        self.assertEqual((receipt["status"], receipt.get("reason")), ("refused", "schedule_page_session_not_valid"), receipt)
        self.assertEqual(self.audience(members), "members")
        self.assertEqual(self.job_save(members, 15)[0], 403)

    def test_a_job_that_is_no_longer_owners_only_gives_its_page_session_back(self):
        anchor = self.open_issue(9207)
        self.catalog("money-back", audience="owners", page=True, page_session=anchor)
        self.assertEqual(self.audience(anchor), "owners")
        self.assertEqual(self.catalog("money-back", page=True)["status"], "appended")
        self.assertEqual((self.audience("schedule:money-back"), self.audience(anchor)), ("members", "members"))


if __name__ == "__main__":
    unittest.main()
