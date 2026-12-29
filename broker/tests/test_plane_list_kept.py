"""The whole list of a project's tickets outlives a restart of the broker (`lists_file`), its pages are asked once more
when Plane gave no answer, and nothing reads the list twice in one answer.

2026-12-26: of 394 reads by the tick, six had no answer from Plane and one no backlog. Four of the six came within ten
minutes of a restart, on the 14 pages of the whole list, of which one took longer than a call may.

    python3 -m unittest discover -s broker/tests -p test_plane_list_kept.py -v
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_groom_backlog as groom  # noqa: E402
from test_groom_backlog import NOW, PROJECT, wid  # noqa: E402

LIST = f"projects/{PROJECT}/work-items/"


class Desk(unittest.TestCase):
    def setUp(self):
        self.backlog = groom.Backlog()
        self.backlog.setUp()
        self.addCleanup(self.backlog.doCleanups)
        self.plane, self.items, self.folder = self.backlog.plane, self.backlog.items, tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.plane.counts = True
        for n in range(1, 21):
            self.plane.add(n)
        self.now, self.mono, self.lines = NOW, 1000.0, []
        self.start()

    def start(self, sites=None, send=None):
        """A broker starts: nothing in memory but what its file gives back."""
        sites = sites or self.backlog.desk.sites
        self.desk = self.backlog.desk = broker.PlaneDesk(sites, self.backlog.dir.name, send=send or self.plane, clock=lambda: self.now, monotonic=lambda: self.mono, spawn=lambda run: run())
        fake = type("B", (), {"plane": self.desk, "clock": staticmethod(lambda: self.now), "log": staticmethod(lambda **f: self.lines.append(f))})()
        self.desk.lists_store = broker.lists_file(fake, self.folder.name)
        self.counts = self.desk.lists_store.load()

    def pages(self, start=0):
        """The reads of the project's list: [how many a page, by what]."""
        asked = [dict(part.split("=", 1) for part in query.split("&")) for method, route, query in self.plane.calls[start:] if (method, route) == ("GET", LIST)]
        return [(int(q["per_page"]), q["order_by"]) for q in asked]

    def kept(self, change=None):
        """What the file holds; with `change`, written back changed."""
        path = os.path.join(self.folder.name, broker.PLANE_LISTS_FILE)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        (one,) = data["stores"]["plane_lists"]["lists"]
        if change:
            change(one)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
        return one


class Restart(Desk):
    def test_only_what_changed_is_read_after_a_restart(self):
        self.items(backlog=True, offset=0)
        self.assertEqual(self.pages(), [(500, "created_at")], "the first read, with none held: whole")
        self.assertEqual(self.kept()["read_at"], int(NOW))
        self.plane.items[wid(3)].update(name="Renamed", updated_at=groom.RECENT)
        self.now, self.mono, before = self.now + 600, 5.0, len(self.plane.calls)        # the clock of a new process starts anywhere
        self.start()
        self.assertEqual(self.counts, {"plane_lists": 1})
        rows = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual(self.pages(before), [(100, "-updated_at")], "one page: what changed since")
        self.assertEqual((len(rows), rows[3]["name"]), (20, "Renamed"))

    def test_its_age_goes_on_over_the_restart(self):
        self.items(backlog=True, offset=0)
        self.now, before = self.now + broker.PLANE_LIST_REFRESH_SECONDS + 1, len(self.plane.calls)
        self.start()
        self.items(backlog=True, offset=0)
        self.assertEqual(sorted(self.pages(before)), [(100, "-updated_at"), (500, "created_at")], "past the hour: the whole one beside the request, once")
        self.assertEqual(self.kept()["read_at"], int(self.now), "and kept anew")

    def test_a_deleted_ticket_ends_in_a_whole_read(self):
        self.items(backlog=True, offset=0)
        del self.plane.items[wid(4)]
        before = len(self.plane.calls)
        self.start()
        rows = [row["sequence_id"] for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]]
        self.assertEqual(self.pages(before), [(100, "-updated_at"), (500, "created_at")])
        self.assertNotIn(4, rows)

    def test_one_that_does_not_fit_is_thrown_away(self):
        self.items(backlog=True, offset=0)
        good = json.loads(json.dumps(self.kept()))
        for name, change in (("other fields", {"fields": "id,name,updated_at"}), ("another workspace", {"plane": [good["plane"][0], "other"]}),
                             ("another Plane", {"plane": ["https://elsewhere.example.test", good["plane"][1]]}), ("too old", {"read_at": int(NOW) - broker.PLANE_LIST_KEEP_SECONDS}),
                             ("from later", {"read_at": int(NOW) + 60}), ("no time", {"read_at": None}), ("a project that is no id", {"project": "ACME"}), ("a business not served", {"business": "other"}),
                             ("a hole in it", {"rows": good["rows"][:-1] + [{"id": "x"}]}), ("a row without its time", {"rows": good["rows"][:-1] + [{"id": wid(20)}]}), ("empty", {"rows": []})):
            with self.subTest(name):
                self.kept(lambda one: (one.clear(), one.update({**good, **change})))
                before = len(self.plane.calls)
                self.start()
                self.assertEqual((self.counts, self.desk._lists), ({"plane_lists": 0}, {}))
                self.assertEqual(len(self.items(backlog=True, offset=0)["projects"][0]["backlog"]), 20)
                self.assertEqual(self.pages(before), [(500, "created_at")], "read whole, as without a file")

    def test_a_damaged_file_costs_a_read_and_nothing_else(self):
        self.items(backlog=True, offset=0)
        with open(os.path.join(self.folder.name, broker.PLANE_LISTS_FILE), "w", encoding="utf-8") as handle:
            handle.write("{damaged")
        self.start()
        self.assertEqual(self.counts, {})
        self.assertEqual(len(self.items(backlog=True, offset=0)["projects"][0]["backlog"]), 20)

    def test_a_disk_that_is_full_costs_the_answer_nothing(self):
        with mock.patch.object(self.desk.lists_store, "_replace", side_effect=OSError(28, "full")), mock.patch.object(self.desk, "log", lambda **f: self.lines.append(f)):
            self.assertEqual(len(self.items(backlog=True, offset=0)["projects"][0]["backlog"]), 20)
        self.assertIn(("write_failed", broker.PLANE_LISTS_FILE), [(line.get("result"), line.get("file")) for line in self.lines])


class OneList(Desk):
    def test_the_open_tickets_numbers_come_from_the_list_read_anyway(self):
        self.plane.add(21, state=groom.DONE)
        self.plane.items[wid(7)]["updated_at"] = groom.RECENT
        catalog = self.items(backlog=True, offset=0)["projects"][0]["catalog"]
        self.assertEqual(len(self.pages()), 1, "the list, once")
        self.assertEqual((catalog["refs"][0], len(catalog["refs"])), ("ACME-7", 20), "the newest change first, open ones only")

    def test_a_project_nobody_lists_still_has_them(self):
        self.plane.labels.pop(groom.READY)
        found = self.desk.items("example", ("ACME",), "ghost-ready", accounts={}, start=())
        self.assertEqual(len(found["projects"][0]["catalog"]["refs"]), 20)

    def test_a_snapshot_reads_no_page_for_them(self):
        [project] = self.desk.snapshot("example", ("ACME",))["projects"]
        self.assertEqual((len(self.pages()), len(project["catalog"]["refs"])), (1, 20))


class AskedOnceMore(Desk):
    def slow(self, fails: int, reason: str = "no_answer:TimeoutError", status: int = 0):
        """The list's first `fails` pages fail so."""
        self.waits, left = [], [fails]

        def send(method, url, headers, body, timeout):
            if f"/{LIST}?" in url:
                self.waits.append(timeout)
                if left[0]:
                    left[0] -= 1
                    self.mono += timeout
                    raise broker.PlaneError(reason, status)
            return self.plane(method, url, headers, body, timeout)
        self.start(send=send)

    def test_a_page_with_no_answer_is_asked_once_more_and_for_longer(self):
        self.slow(1)
        self.assertEqual(len(self.items(backlog=True, offset=0)["projects"][0]["backlog"]), 20)
        self.assertEqual(self.waits, [broker.PLANE_CALL_SECONDS, broker.PLANE_PAGE_AGAIN_SECONDS])

    def test_the_page_of_what_changed_too(self):
        self.items(backlog=True, offset=0)
        self.slow(1)
        self.assertEqual(self.counts, {"plane_lists": 1})
        self.items(backlog=True, offset=0)
        self.assertEqual(self.waits, [broker.PLANE_CALL_SECONDS, broker.PLANE_PAGE_AGAIN_SECONDS])

    def test_twice_is_the_end(self):
        self.slow(2)
        with self.assertRaises(broker.PlaneError):
            self.items(backlog=True, offset=0)
        self.assertEqual(len(self.waits), 2)

    def test_never_past_the_requests_own_time(self):
        self.slow(1)
        with mock.patch.object(broker, "PLANE_DEADLINE_SECONDS", broker.PLANE_CALL_SECONDS + 3):
            self.items(backlog=True, offset=0)
        self.assertEqual(self.waits, [broker.PLANE_CALL_SECONDS, 3.0])

    def test_a_refusal_is_not_asked_again(self):
        self.slow(1, "refused", 403)
        with self.assertRaises(broker.PlaneError):
            self.items(backlog=True, offset=0)
        self.assertEqual(len(self.waits), 1)


if __name__ == "__main__":
    unittest.main()
