"""A scheduled job follows up its own earlier tickets (agentlib/ownfollow.py;
docs/schedules.md, "A job follows up its own tickets"; GS-301).

Three fixture tickets of the UI review: one merged (done), one open for 15
days, one declined. The merged one's after picture is queued for judging,
the open one is raised to the lead, the declined one's idea is not proposed
again.
"""

import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import ownfollow, schedules, trackeritems, trackerread

NOW = datetime(2026, 12, 10, 19, 10, tzinfo=timezone.utc)


def stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


MERGED = {"ref": "ticket 700", "url": "https://plane.example/bromigos/browse/ticket 700/", "title": "Tray icon menu gets hover hints",
          "state": "Done", "group": "completed", "key": "schedule/ui-review/4701/1", "created_at": stamp(9), "updated_at": stamp(2)}
OPEN = {"ref": "ticket 688", "url": "https://plane.example/bromigos/browse/ticket 688/", "title": "Watch face shows the shift's state in one glance",
        "state": "Backlog", "group": "backlog", "key": "schedule/ui-review/4600/2", "created_at": stamp(15), "updated_at": stamp(1)}
DECLINED = {"ref": "ticket 650", "url": "https://plane.example/bromigos/browse/ticket 650/", "title": "Animated starfield behind the Command Center",
            "state": "Cancelled", "group": "cancelled", "key": "schedule/ui-review/4500/1", "created_at": stamp(20), "updated_at": stamp(12)}


class Follow(unittest.TestCase):
    def test_three_tickets_three_ways(self):
        followed = ownfollow.follow([MERGED, OPEN, DECLINED], NOW)
        self.assertEqual([r["ref"] for r in followed["judge"]], ["ticket 700"], "the merged one's after picture is queued for judging")
        self.assertEqual([(r["ref"], r["days"]) for r in followed["to_lead"]], [("ticket 688", 15)], "the open one goes to the lead")
        self.assertEqual([r["ref"] for r in followed["declined"]], ["ticket 650"], "the declined one is remembered")
        section = ownfollow.prompt_section(followed)
        self.assertIn("Done in the last 14 days: judge each", section)
        self.assertIn("- ticket 700 Tray icon menu gets hover hints", section)
        self.assertIn("- ticket 688 Watch face shows the shift's state in one glance (15 days)", section)
        self.assertIn("never propose these ideas again", section)
        self.assertIn("- ticket 650 Animated starfield behind the Command Center", section)

    def test_the_edges(self):
        young = dict(OPEN, ref="ticket 689", created_at=stamp(13))
        old_done = dict(MERGED, ref="ticket 600", updated_at=stamp(30))
        started = dict(OPEN, ref="ticket 690", group="started", state="In Progress", created_at=stamp(40))
        followed = ownfollow.follow([young, old_done, started, dict(OPEN, ref="ticket 691", created_at=None)], NOW)
        self.assertEqual(followed["judge"], [], "judged once, in the days after it was done")
        self.assertEqual([r["ref"] for r in followed["to_lead"]], ["ticket 690"], "open is open in any open state; under 14 days is not yet")

    def test_the_lead_gets_one_ticket_per_item_ever(self):
        followed = ownfollow.follow([MERGED, OPEN, DECLINED], NOW)
        [entry] = ownfollow.lead_entries(followed, "UI review", "agents", "https://github.com/acme/agents/actions/runs/1")
        self.assertEqual(entry["labels"], ["for:lead"])
        self.assertTrue(entry["title"].startswith("Decide ticket 688: open 15 days"))
        self.assertIn("https://plane.example/bromigos/browse/ticket 688/", entry["text"])
        self.assertRegex(entry["identity"], r"\Afinding/[0-9a-f]{16}/20261125\Z", "keyed by the item and the day it was made")
        self.assertTrue(trackeritems.IDENTITY_RE.fullmatch(entry["identity"]))
        later = ownfollow.follow([dict(OPEN, updated_at=stamp(0))], NOW + timedelta(days=3))
        self.assertEqual(ownfollow.lead_entries(later, "UI review", "agents")[0]["identity"], entry["identity"], "the same key on every run")

    def test_a_declined_idea_is_not_proposed_again(self):
        followed = ownfollow.follow([MERGED, OPEN, DECLINED], NOW)
        proposals = [{"title": "Animated starfield behind the Command Center screen"}, {"title": "Bigger tap targets on the phone's COMMS list"}]
        kept, notes = ownfollow.drop_declined(proposals, followed)
        self.assertEqual([p["title"] for p in kept], ["Bigger tap targets on the phone's COMMS list"])
        self.assertEqual(len(notes), 1)
        self.assertIn("ticket 650 proposed this and it was declined", notes[0])


class Snapshot(unittest.TestCase):
    def test_the_snapshot_keeps_the_jobs_own_items_checked(self):
        document = {"schema": 1, "kind": "plane", "workspace": "bromigos", "web": "", "projects": [], "documents": [],
                    "own": [MERGED, dict(OPEN, key="lead/x/1"), dict(DECLINED, ref="nope"), OPEN], "own_more": 3}
        shaped = trackerread.shape(document)
        self.assertEqual([i["ref"] for i in shaped["own"]], ["ticket 700", "ticket 688"], "an item of another key or no reference is dropped")
        self.assertEqual(shaped["own_more"], 3)
        self.assertEqual(ownfollow.own_items({"schema": 1, "trackers": [shaped]}), shaped["own"])
        self.assertNotIn("own", trackerread.shape(dict(document, own=None)))

    def test_fetch_asks_for_the_jobs_own_items_only_when_told(self):
        sent = []

        class Tickets:
            projects = [type("P", (), {"identifier": "BROMI"})()]
            documents = ""

        cfg = type("Cfg", (), {"trackers": ["plane"], "plane": Tickets})()

        def answer(request, max_bytes, timeout):
            import json
            sent.append(json.loads(request.data))
            return 200, {"schema": 1, "kind": "plane", "projects": [], "documents": []}
        trackerread.fetch(cfg, "https://broker.example", lambda audience: "t", answer, own="ui-review")
        trackerread.fetch(cfg, "https://broker.example", lambda audience: "t", answer)
        self.assertEqual(sent, [{"projects": ["BROMI"], "documents": "", "own": "ui-review"}, {"projects": ["BROMI"], "documents": ""}])


class Schedule(unittest.TestCase):
    JOB = "---\nname: UI review\nwhen: daily 11:10\ntools: [github-read, tracker-read]\nmay_file: 2\nfile_to: tracker\nfollow_up_own: true\n---\nReview the screens today.\n"

    def test_the_key_needs_the_tracker(self):
        self.assertTrue(schedules.parse("ui-review", self.JOB).follow_up_own)
        self.assertFalse(schedules.parse("ui-review", self.JOB.replace("follow_up_own: true\n", "")).follow_up_own)
        for bad in (self.JOB.replace("file_to: tracker\n", ""), self.JOB.replace("tools: [github-read, tracker-read]", "tools: [github-read]"),
                    self.JOB.replace("follow_up_own: true", "follow_up_own: yes please")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("ui-review", bad)

    def test_the_ui_review_follows_up_its_own(self):
        import os
        from agentlib import config
        folder = os.path.join(config.repo_root(), "schedules")
        if not os.path.exists(os.path.join(folder, "ui-review.md")):
            self.skipTest("the company's own jobs are not in a copy")
        job = schedules.load_one(folder, "ui-review")
        self.assertTrue(job.follow_up_own)


if __name__ == "__main__":
    unittest.main()
