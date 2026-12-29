"""What the owner asked for (scripts/agentlib/asks.py; docs/pages.md, "Parts
built by code"): the requests table is built by code from the tracker
snapshot's `asks` and the GitHub snapshot, a page file names the parts code
fills, and the run fills them, never the model."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import asks, pagefile, schedules, trackerread

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import doctor  # noqa: E402
import schedule as schedule_script  # noqa: E402

NOW = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc)


def ask(ref, group, quote, date="2026-12-02", updated="2026-12-02T20:00:00Z", assignees=()):
    return {"ref": ref, "url": f"https://plane.example/acme/browse/{ref}/", "title": f"Title of {ref}", "state": group.title(), "group": group,
            "assignees": list(assignees), "quote": quote, "date": date, "created_at": "2026-12-01T10:00:00Z", "updated_at": updated}


SNAPSHOT = {"schema": 1, "trackers": [{"kind": "plane", "projects": [], "asks": [
    ask("ticket 1112", "unstarted", "what can we do to not get stuck", assignees=["revolver_lynx"]),
    ask("ticket 1113", "started", "what can we do to not get stuck"),
    ask("ticket 1119", "unstarted", "add X11 support for the OS.", updated="2026-11-30T09:00:00Z"),
    ask("ticket 1118", "completed", "lighter themes", date="2026-12-01"),
    ask("ticket 1117", "cancelled", "a security ghost", date="2026-12-01"),
    ask("ticket 1105", "completed", "guides and blog posts", date="2026-11-29"),
    ask("ticket 1104", "started", "screenshots in notes", date="2026-11-28", updated="2026-11-28T09:00:00Z"),
]}]}

REPO = {"visibility": "private", "open_counts": {"issues": 1, "pull_requests": 1},
        "open_issues": [{"number": 40, "title": "Work notes carry screenshots", "body": "", "updated_at": "2026-11-28T09:00:00Z",
                         "url": "https://github.com/o/agents/issues/40"}],
        "open_pull_requests": [{"number": 812, "title": "The hand-off ladder", "body": "Closes ticket 1112", "draft": False,
                                "updated_at": "2026-12-02T21:00:00Z", "url": "https://github.com/o/agents/pull/812"}],
        "closed_in_last_14_days": [{"number": 800, "title": "Lite themes", "merged_at": "2026-12-02T12:00:00Z",
                                    "closed_at": "2026-12-02T12:00:00Z", "updated_at": "2026-12-02T12:00:00Z",
                                    "url": "https://github.com/o/agents/pull/800"}]}


def data_dir() -> str:
    root = tempfile.mkdtemp()
    with open(os.path.join(root, "agents.json"), "w", encoding="utf-8") as handle:
        json.dump(REPO, handle)
    with open(os.path.join(root, "_tracker.json"), "w", encoding="utf-8") as handle:
        json.dump({"not": "a repository"}, handle)
    return root


class Rows(unittest.TestCase):
    def setUp(self):
        self.dir = data_dir()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.table = asks.rows(SNAPSHOT, self.dir, NOW)
        self.by_ticket = {row["refs"][0]: row for row in self.table}

    def test_one_row_per_request_newest_first(self):
        self.assertEqual([row["refs"] for row in self.table],
                         [["ticket 1112", "ticket 1113"], ["ticket 1119"], ["ticket 1118"], ["ticket 1117"], ["ticket 1105"], ["ticket 1104"]])
        self.assertEqual(self.by_ticket["ticket 1112"]["quote"], "what can we do to not get stuck")

    def test_each_rows_state_from_its_tickets_and_github(self):
        states = {ref: row["state"] for ref, row in self.by_ticket.items()}
        self.assertEqual(states, {"ticket 1112": "in review",      # an open pull request names it
                                  "ticket 1119": "ticketed",       # waits, nothing on GitHub
                                  "ticket 1118": "live",           # done, and a merged pull request names it
                                  "ticket 1117": "dropped",        # cancelled
                                  "ticket 1105": "done",           # done, no pull request
                                  "ticket 1104": "being built"})   # started, an issue names it
        self.assertEqual(self.by_ticket["ticket 1112"]["pulls"], [{"display": "control#812", "url": "https://github.com/o/agents/pull/812", "state": "open"}])
        self.assertEqual(self.by_ticket["ticket 1104"]["issues"], ["control#40"])
        self.assertEqual(self.by_ticket["ticket 1112"]["holder"], "revolver_lynx")
        self.assertEqual(self.by_ticket["ticket 1119"]["holder"], "nobody yet")

    def test_stuck_is_more_than_a_day_without_a_change(self):
        self.assertEqual(sorted(ref for ref, row in self.by_ticket.items() if row["stuck"]), ["ticket 1104", "ticket 1119"])

    def test_counts_and_the_filled_parts(self):
        self.assertEqual(asks.counts(self.table), {"asked": 1, "being built": 1, "in review": 1, "live": 2})
        self.assertTrue(asks.fill_counts(self.table)["text"].startswith("**1** asked · **1** being built · **1** in review · **2** live"))
        stuck = asks.fill_stuck(self.table)["items"]
        self.assertEqual([(i["text"].split(" · ")[1], i["who"]) for i in stuck], [("ticket 1119", "nobody yet"), ("ticket 1104, control#40", "nobody yet")])
        requests = asks.fill_requests(self.table)["items"]
        self.assertEqual(len(requests), 6)
        self.assertTrue(all(len(i["text"]) <= 200 and len(i["who"]) <= 60 for i in requests))
        self.assertIn("PR control#812 (open)", requests[0]["text"])
        self.assertEqual(asks.fill_stuck([])["items"][0]["text"], "Nothing has been stuck for more than a day.")

    def test_no_asks_no_rows(self):
        self.assertEqual(asks.rows(None, self.dir, NOW), [])
        self.assertEqual(asks.fill_requests([])["items"][0]["text"], "No request of the owner's is in the tracker yet.")


PAGE = {"schema": 1, "title": "What you asked for", "pinned": True, "widgets": [
    {"id": "counts", "kind": "note", "title": "Where they stand", "options": {"fill": "owner_asks.counts"}},
    {"id": "stuck", "kind": "checklist", "title": "Stuck for more than a day", "options": {"fill": "owner_asks.stuck"}},
    {"id": "requests", "kind": "checklist", "title": "Every request", "options": {"fill": "owner_asks.requests"}},
    {"id": "note", "kind": "note", "title": "What moved"}]}
JOB = """---
name: Owner asks
when: daily 06:00
tools: [github-read, tracker-read]
page: true
tracker_asks: true
---
Say what moved since the last run, in one short note.
"""


class Filled(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        for folder, name, text in (("schedules", "owner-asks.md", JOB), ("pages", "owner-asks.json", json.dumps(PAGE))):
            os.makedirs(os.path.join(self.root, folder))
            with open(os.path.join(self.root, folder, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        self.dir = data_dir()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_page_file_names_the_parts_code_fills(self):
        page = pagefile.load(self.root, "owner-asks")
        self.assertEqual([(w.get("options") or {}).get("fill") for w in page["widgets"]], ["owner_asks.counts", "owner_asks.stuck", "owner_asks.requests", None])
        self.assertEqual(pagefile.fills(page), ["owner_asks.counts", "owner_asks.requests", "owner_asks.stuck"])
        bad = [dict(PAGE["widgets"][0], options={"fill": "owner_asks.nope"}), dict(PAGE["widgets"][0], options={"fill": "owner_asks.stuck"}),
               dict(PAGE["widgets"][0], options={"fill": "owner_asks.counts", "text": "typed"}),
               dict(PAGE["widgets"][1], source={"name": "store.work"}), dict(PAGE["widgets"][0], options={"fill": 3}),
               dict(PAGE["widgets"][0], fill="owner_asks.counts")]
        for widget in bad:
            with self.subTest(widget=widget), self.assertRaises(pagefile.PageFileError):
                pagefile.check({**PAGE, "widgets": [widget] + PAGE["widgets"][1:] if widget["id"] != "note" else PAGE["widgets"][:3] + [widget]}, "x")

    def test_the_run_builds_them_and_the_store_takes_the_save(self):
        sent = []

        def broker(grant, method, path, body, sleep=None):
            sent.append((path, body))
            if path.endswith("/live"):
                return 200, {"widgets": [{"id": w["id"]} for w in sent[0][1]["widgets"]]}
            return 200, {"status": "saved", "version": 1, "page_id": "pg_" + "a" * 26}

        job = schedules.load_one(os.path.join(self.root, "schedules"), "owner-asks")
        self.assertTrue(job.tracker_asks)
        # As the run does for a `tracker_asks` job: the table beside the snapshot, then the page's fills from it.
        schedule_script.write_json(os.path.join(self.dir, schedule_script.ASKS_FILE), {"schema": 1, "requests": asks.rows(SNAPSHOT, self.dir, NOW)})
        filled = schedule_script.page_fills(self.dir)
        with mock.patch("ghosts_mcp.with_retries", broker):
            record = schedule_script.write_page(job, "## For the page\nTwo moved.", {"grant": "S" * 43}, root=self.root, run="1-1", filled=filled)
        self.assertTrue(record["written"], record)
        widgets = {w["id"]: w for w in sent[0][1]["widgets"]}
        self.assertNotIn("fill", json.dumps(sent[0][1]), "the store never sees the builder's name")
        self.assertIn("**1** in review", widgets["counts"]["options"]["text"])
        self.assertEqual(len(widgets["requests"]["options"]["items"]), 6)
        self.assertEqual(widgets["note"]["options"]["text"], "Two moved.")
        spec = importlib.util.spec_from_file_location("store_pages", os.path.join(ROOT, "sessions", "pages.py"))
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
        store.check_declaration(sent[0][1], lambda text: text)

    def test_a_part_that_cannot_be_built_says_so_and_the_page_is_still_written(self):
        page = pagefile.load(self.root, "owner-asks")
        body = pagefile.save_body(page, "owner-asks", "note", "k", "why", filled={})
        widgets = {w["id"]: w for w in body["widgets"]}
        self.assertEqual(widgets["counts"]["options"], {"text": pagefile.UNFILLED})
        self.assertEqual(widgets["stuck"]["options"]["items"][0]["text"], pagefile.UNFILLED)
        self.assertEqual(schedule_script.page_fills(self.dir), {}, "no table this run: nothing filled")

    def test_tracker_asks_only_with_a_page_and_the_tracker(self):
        for text in (JOB.replace("page: true\n", ""), JOB.replace("tools: [github-read, tracker-read]", "tools: [github-read]"),
                     JOB.replace("tracker_asks: true", "tracker_asks: yes")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("owner-asks", text)

    def test_every_builder_a_page_file_may_name_exists_for_its_kind(self):
        for name, kind in pagefile.FILLS.items():
            if name.startswith("owner_asks."):
                self.assertEqual(asks.BUILDERS[name][0], kind, name)


class Snapshot(unittest.TestCase):
    def test_the_snapshot_keeps_the_asks_field_by_field(self):
        shaped = trackerread.shape({"schema": 1, "kind": "plane", "projects": [], "asks_more": 3, "asks": [
            ask("ticket 1", "completed", "x"), {"ref": "not a ref"}, dict(ask("ticket 2", "started", "y"), date="tuesday", extra="dropped")]})
        self.assertEqual([(a["ref"], a["date"]) for a in shaped["asks"]], [("ticket 1", "2026-12-02"), ("ticket 2", None)])
        self.assertNotIn("extra", shaped["asks"][1])
        self.assertEqual(shaped["asks_more"], 3)
        self.assertNotIn("asks", trackerread.shape({"schema": 1, "kind": "plane", "projects": []}))

    def test_only_a_tracker_asks_job_asks_and_only_plane(self):
        sent = []

        class Cfg:
            trackers = ("plane", "linear")
            plane = linear = type("T", (), {"projects": [type("P", (), {"identifier": "BROMI"})()], "documents": ""})()

        def answer(request, most, timeout):
            sent.append((request.full_url, json.loads(request.data)))
            return 200, {"schema": 1, "kind": "plane", "projects": []}

        trackerread.fetch(Cfg(), "https://broker", lambda audience: "t", answer, asks=True)
        trackerread.fetch(Cfg(), "https://broker", lambda audience: "t", answer)
        self.assertEqual([("asks" in body, url.rsplit("/", 2)[1]) for url, body in sent],
                         [(True, "plane"), (False, "linear"), (False, "plane"), (False, "linear")])

    def test_the_observe_job_asks_when_its_schedule_says_so(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "schedules"))
        with open(os.path.join(root, "schedules", "owner-asks.md"), "w", encoding="utf-8") as handle:
            handle.write(JOB)
        with mock.patch("agentlib.config.repo_root", return_value=root):
            with mock.patch.dict(os.environ, {"IN_SCHEDULE": "owner-asks"}):
                self.assertTrue(doctor.wants_asks())
            with mock.patch.dict(os.environ, {"IN_SCHEDULE": "missing"}):
                self.assertFalse(doctor.wants_asks())


if __name__ == "__main__":
    unittest.main()
