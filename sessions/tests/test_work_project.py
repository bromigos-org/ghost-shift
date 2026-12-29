"""Where each row of work belongs: every `store.work` row says
its tracker project or repository (`project`), a list widget maps it
(`map.project`), and the Overnight Dossier's work lists show it.

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN), like the other store tests."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_overview as V  # noqa: E402
import test_pages as D  # noqa: E402
import test_sessions as T  # noqa: E402
import test_tracker as K  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DatabaseCase, fleet_event  # noqa: E402

UTC = timezone.utc
OVERNIGHT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "pages", "overnight.json")


def overnight_work_lists():
    with open(OVERNIGHT, encoding="utf-8") as handle:
        page = json.load(handle)
    return [w for w in page["widgets"] if w["kind"] == "list" and w.get("source", {}).get("name") == "store.work"]


# ------------------------------------------------------------------ no database

class ProjectMapTest(unittest.TestCase):
    def test_a_list_maps_project(self):
        widget = P.check_widget({"id": "l", "kind": "list", "title": "L", "source": {"name": "store.work"},
                                 "map": {"select": "now", "title": "title", "project": "project", "detail": "plain"}}, D.same)
        self.assertEqual(widget["map"]["project"], "project")
        rows = {"now": [{"title": "Fix the parser", "project": "agents", "plain": "Checks running"},
                        {"title": "A job's run", "project": None, "plain": "Running"},
                        {"title": "Tidy the\nnames", "project": "ACME\x07", "plain": None}]}
        items = P.apply_map(widget, rows)["items"]
        self.assertEqual([(i["title"], i["project"]) for i in items],
                         [("Fix the parser", "agents"), ("A job's run", None), ("Tidy the names", "ACME")])

    def test_a_list_without_project_reads_as_before(self):
        widget = P.check_widget({"id": "l", "kind": "list", "title": "L", "source": {"name": "store.work"},
                                 "map": {"select": "now", "title": "title"}}, D.same)
        self.assertNotIn("project", P.apply_map(widget, {"now": [{"title": "x", "project": "agents"}]})["items"][0])

    def test_project_is_a_lists_field_only(self):
        # A bars widget never took it, and still does not; a misspelt field is refused as before.
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "b", "kind": "bars", "title": "B", "source": {"name": "store.prs"},
                            "map": {"select": "by_repo", "label": "key", "value": "merged", "project": "key"}}, D.same)
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "l", "kind": "list", "title": "L", "source": {"name": "store.work"},
                            "map": {"select": "now", "title": "title", "projects": "project"}}, D.same)


    def test_every_work_list_maps_project(self):
        lists = overnight_work_lists()
        self.assertEqual({w["map"]["select"] for w in lists}, {"needs_you", "stopped", "set_aside", "now", "done"})
        for widget in lists:
            with self.subTest(widget=widget["id"]):
                self.assertEqual(P.check_widget(widget, D.same)["map"].get("project"), "project")


# ------------------------------------------------------------------ database

def feed(state: dict, tenant, anchor: str, digit: str, occurred: datetime, repo: str = "app") -> dict:
    event = fleet_event("state.changed", key=f"state/{ids.session_id(tenant.id, anchor)}/{digit * 64}", anchor=anchor,
                        payload={"repo": repo, "issue": int(anchor.rsplit("#", 1)[1]), **state})
    event["source"]["adapter"] = "feed"
    event["occurred_at"] = V.iso(occurred)
    return event


@unittest.skipUnless(T.DSN, "SESSIONS_TEST_DSN is not set")
class CommandProjectTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = K.tracker_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.now = datetime.now(UTC).replace(microsecond=0)
        cls.bromigos = cls.config.tenants["bromigos"]

    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        self.assertTrue(all(r["status"] in ("appended", "duplicate") for r in answer["receipts"]), answer)
        return answer["receipts"]

    def test_every_row_says_where_it_belongs(self):
        now, b = self.now, self.bromigos
        stuck = feed({"lane": "needs_you", "phrase": "Stuck", "next_actor": "owner"}, b, "github:42#9201", "1", now - timedelta(hours=3))
        working = feed({"lane": "working", "phrase": "Checks running", "next_actor": "ghost"}, b, "github:51#9202", "2", now - timedelta(hours=1),
                       repo="lab-infra")
        lead = feed({"lane": "lead", "phrase": "Blocked", "owner_level": False, "triage_lane": "lead"}, b, "github:42#9203", "3", now - timedelta(hours=2))
        merged = fleet_event("pr.merged", key="pr/52/9204/merged", anchor="github:52#9204",
                             payload={"repo": "bromigOS", "pr": 9204, "title": "Boot: quiet splash", "url": "https://github.com/example-org/bromigOS/pull/9204"})
        merged["source"]["adapter"] = "gh-pr"
        merged["occurred_at"] = V.iso(now - timedelta(hours=2))
        failed = V.job("wp-watch", "wed 08:00", at=now - timedelta(hours=4), result="failed", words="failed", occurred=V.iso(now - timedelta(hours=3)))
        proposal = K.item(K.ITEM, "ACME-71", "Proposal: cache the index", "triage", [], None, intake="pending")
        self.receipts([stuck, working, lead, merged, failed, proposal])
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        sid = lambda anchor: ids.session_id(b.id, anchor)  # noqa: E731
        by_session = {}
        for name in ("needs_you", "now", "done", "others", "not_yet", "gone", "decided", "yours", "next"):
            for row in cc[name]:
                with self.subTest(list=name, title=row.get("title")):
                    self.assertIn("project", row, "every row says where it belongs")
                by_session.setdefault(row.get("session_id"), {})[name] = row.get("project")
        self.assertEqual(by_session[sid("github:42#9201")]["needs_you"], "app")
        self.assertEqual(by_session[sid("github:51#9202")]["now"], "lab-infra")
        self.assertEqual(by_session[sid("github:42#9203")]["others"], "app")
        self.assertIn(("Boot: quiet splash", "bromigOS"), [(d["title"], d["project"]) for d in cc["done"]])
        proposals = [n for n in cc["needs_you"] if n.get("ref") == "ACME-71"]
        self.assertEqual([p["project"] for p in proposals], ["ACME"], "a tracker card keeps its tracker project")
        (job_card,) = [n for n in cc["needs_you"] if n.get("schedule_id") == "wp-watch"]
        self.assertIsNone(job_card["project"], "a job's own run belongs to no one project")
        # Exercise the live page route with the actual Overnight work widgets.
        path = "/v1/t/bromigos/pages"
        body = D.page_body(3256, name="overnight-projects", title="Overnight", widgets=overnight_work_lists())
        status, saved, *_ = self.reader.handle(
            "POST", path, {"authorization": f"Bearer {T.KEYS.token(sub=D.OWNER, scp=D.SEND)}"},
            "192.0.2.4", json.dumps(body).encode(),
        )
        self.assertEqual(status, 200, saved)
        status, page = self.get(f"{path}/{saved['page_id']}/live", token=T.KEYS.token(sub=D.OWNER, scp=D.READ))
        self.assertEqual(status, 200, page)
        readings = {w["id"]: w["reading"] for w in page["widgets"]}
        for widget_id, project in {
            "needs-you": "ACME", "stopped": "app", "set-aside": "app", "now": "lab-infra", "done": "bromigOS",
        }.items():
            with self.subTest(widget=widget_id):
                reading = readings[widget_id]
                self.assertEqual(reading["state"], "ok", reading)
                self.assertIn(project, [item["project"] for item in reading["data"]["items"]])


if __name__ == "__main__":
    unittest.main()
