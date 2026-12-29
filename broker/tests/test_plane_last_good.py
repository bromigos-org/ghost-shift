"""A slow Plane never means an empty tick (docs/plane.md, "When Plane is
slow"): the backlog and the owner's cards are left out when Plane is too
slow for them, and the ready items still go out; a read that fails answers
the last good list, each item on it read again by its number first, so an
item closed, changed or gone since never starts. The shift doctor sees each
read (`plane_reads`).

    python3 -m unittest discover -s broker/tests -p test_plane_last_good.py -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import ITEM_A, ITEM_B, ITEM_D, PROJECT, stamp  # noqa: E402

LIST = f"projects/{PROJECT}/work-items/"


def setUpModule():
    test_broker.setUpModule()


class LastGood(test_broker.PlaneCase):
    def age(self, seconds):
        # The last good list read `seconds` earlier (the tick's token is signed for now).
        for held in self.broker.plane._last_good.values():
            held["at"] -= seconds

    def fail_the_list(self, status=504):
        # The list (and each item's own read under it) does not answer; the read by number still does.
        self.fake.fail[LIST] = status

    def test_a_failed_read_answers_the_last_good_list_with_its_age(self):
        good = self.document()
        self.assertEqual([i["id"] for i in good["projects"][0]["items"]], [ITEM_A, ITEM_D])
        self.age(900)
        self.fail_the_list()
        document = self.document()
        self.assertEqual([i["id"] for i in document["projects"][0]["items"]], [ITEM_A, ITEM_D])
        self.assertEqual(document["projects"][0]["items"], good["projects"][0]["items"], "the items as they were read")
        self.assertEqual(document["stale"], {"at": broker._utc(self.now - 900), "age_seconds": 900, "why": "get_projects", "kept": 2, "withheld": 0})
        # Only the ready items: nothing that is only true now is said listed.
        self.assertEqual({k: document[k] for k in ("groom", "keep", "triage", "lanes")}, {"groom": False, "keep": False, "triage": False, "lanes": False})
        self.assertEqual(sorted(document["projects"][0]), ["id", "identifier", "items", "label", "more"])
        failed, served = [line for line in self.lines if line.get("event") == "plane_items"][-2:]
        self.assertEqual((failed["decision"], failed["reason"]), ("failed", "get_projects"))
        self.assertEqual((served["decision"], served["reason"], served["age_seconds"], served["withheld"], served["items"]), ("served", "stale", 900, 0, 2))
        # Each was read again by its number before it went out.
        self.assertEqual(sorted(url.rsplit("/", 2)[-2] for _m, url, _h, _b in self.fake.calls if "/work-items/ACME-" in url)[-2:], ["ACME-10", "ACME-7"])

    def test_an_item_changed_closed_or_gone_since_is_left_out(self):
        self.document()
        self.fail_the_list()
        self.fake.items[3]["updated_at"] = stamp(self.now - 10)          # ITEM_D: a label, an assignee or its text changed
        self.assertEqual([i["id"] for i in self.document()["projects"][0]["items"]], [ITEM_A])
        self.fake.items = [i for i in self.fake.items if i["id"] != ITEM_A]  # ITEM_A: deleted
        document = self.document()
        self.assertEqual((document["projects"][0]["items"], document["stale"]["kept"], document["stale"]["withheld"]), ([], 0, 2))

    def test_a_label_an_assignee_or_a_state_changed_is_left_out_even_with_the_same_time(self):
        for change in ({"labels": [test_broker.OTHER_LABEL]}, {"assignees": [test_broker.MEMBER]}, {"state": test_broker.DONE}):
            with self.subTest(change=change):
                self.setUp()
                self.document()
                self.fail_the_list()
                self.fake.items[0].update(change)       # ITEM_A, its `updated_at` as it was
                self.assertEqual([i["id"] for i in self.document()["projects"][0]["items"]], [ITEM_D])

    def test_an_item_not_read_again_is_left_out(self):
        self.document()
        self.fail_the_list()
        self.fake.fail["work-items/ACME-7"] = 503
        self.assertEqual([i["id"] for i in self.document()["projects"][0]["items"]], [ITEM_D])

    def test_no_list_too_old_or_none_yet_is_502_as_before(self):
        self.fail_the_list()
        self.assertEqual(self.items(), (502, {"error": "plane did not answer as expected"}))
        del self.fake.fail[LIST]
        self.document()
        self.fail_the_list()
        self.age(broker.PLANE_LAST_GOOD_SECONDS + 1)
        self.assertEqual(self.items()[0], 502)

    def test_a_refusal_is_still_a_failed_read(self):
        # Not slowness: a token Plane no longer takes or a route gone, which reading each item again would meet too.
        self.document()
        self.fail_the_list(403)
        self.assertEqual(self.items(), (502, {"error": "plane did not answer as expected"}))
        self.assertEqual(self.broker.plane.reads_observed("example")["newest"][0]["outcome"], "failed")

    def test_the_list_is_the_answer_to_the_same_request(self):
        self.document()
        self.fail_the_list()
        other = json.dumps({"projects": ["ACME"], "label": "ghost-ready", "accounts": {"builder": "builder@example.invalid"}}).encode()
        self.assertEqual(self.items(body=other)[0], 502, "another roster: its own last good list, and there is none")

    def test_no_time_left_to_read_them_again_is_no_list(self):
        self.document()
        desk = self.broker.plane
        self.assertIsNone(desk.last_good("example", ("ACME",), "ghost-ready", "deadline", seconds=broker.PLANE_RECHECK_MIN_SECONDS - 0.1))
        self.assertIsNotNone(desk.last_good("example", ("ACME",), "ghost-ready", "deadline", seconds=broker.PLANE_RECHECK_MIN_SECONDS))

    def test_a_restart_keeps_the_last_good_list_and_the_book(self):
        self.document()
        record = broker.PlaneGoodRecord(self.broker.plane)
        kept = json.loads(json.dumps(record.snapshot(self.now)))
        again = broker.PlaneDesk(self.broker.plane.sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.assertEqual(broker.PlaneGoodRecord(again).restore(kept, self.now + 60), 2, "the list and the one read")
        self.broker.plane = again
        self.fail_the_list()
        document = self.document()
        self.assertEqual(([i["id"] for i in document["projects"][0]["items"]], document["stale"]["kept"]), ([ITEM_A, ITEM_D], 2),
                         "read again after the restart: its stamps compare as before")
        self.assertEqual(again.reads_observed("example")["day"]["stale"], 1)
        # Too old, or not a list: nothing comes back.
        later = broker.PlaneDesk()
        self.assertEqual(broker.PlaneGoodRecord(later).restore(kept, self.now + broker.PLANE_LAST_GOOD_SECONDS + 1), 1, "the read only: the list is too old")
        self.assertEqual(later._last_good, {})
        self.assertEqual(broker.PlaneGoodRecord(broker.PlaneDesk()).restore({"good": [["x"]], "reads": {"Not A Name!": []}}, self.now), 0)
        with self.assertRaises(ValueError):
            broker.PlaneGoodRecord(broker.PlaneDesk()).restore({"good": {}}, self.now)

    def test_only_the_newest_lists_are_kept_a_business(self):
        """Each tick's request names the ghosts that may start then, so most made a new key; each list was kept for good, a
        megabyte or more, and the broker grew by about 100 MiB an hour until it was killed (2026-12-24, three times in a
        night). Now only the newest MAX_PLANE_LAST_GOOD a business, and none older than a last good list may be."""
        most = getattr(broker, "MAX_PLANE_LAST_GOOD", 6)       # so the test says what it finds on a broker from before, too
        desk = broker.PlaneDesk(clock=lambda: self.now)
        doc = {"schema": 1, "projects": [{"identifier": "ACME", "id": PROJECT, "label": "ghost-ready", "items": [{"id": ITEM_A}], "more": False}]}
        stamps = {ITEM_A: ("2026-12-24T10:00:00Z", 0, "", (), ())}
        for n in range(40):
            self.now += 60
            desk._keep_good("example", ("ACME",), "ghost-ready", {}, (f"ghost-{n}",), doc, stamps, {})
        desk._keep_good("other", ("OTHR",), "ghost-ready", {}, (), doc, stamps, {})
        kept = [key for key in desk._last_good if key[0] == "example"]
        self.assertEqual([key[4] for key in kept], [(f"ghost-{n}",) for n in range(40 - most, 40)], "the newest, oldest first")
        self.assertEqual(len([key for key in desk._last_good if key[0] == "other"]), 1, "another business's own")
        # One older than a last good list may be leaves at the next keep.
        self.now += broker.PLANE_LAST_GOOD_SECONDS + 1
        desk._keep_good("example", ("ACME",), "ghost-ready", {}, ("ghost-new",), doc, stamps, {})
        self.assertEqual([key[4] for key in desk._last_good], [("ghost-new",)])
        # A restart takes back the newest alone, as many as that.
        many = broker.PlaneDesk(clock=lambda: self.now)
        for n in range(20):
            many._keep_good("example", ("ACME",), "ghost-ready", {}, (f"g{n}",), doc, stamps, {})
            many._last_good[next(reversed(many._last_good))]["at"] = self.now - 20 + n
        kept = json.loads(json.dumps(broker.PlaneGoodRecord(many).snapshot(self.now)))
        again = broker.PlaneDesk()
        broker.PlaneGoodRecord(again).restore(kept, self.now)
        self.assertEqual([key[4] for key in again._last_good], [(f"g{n}",) for n in range(20 - most, 20)])

    def test_the_doctor_sees_each_read(self):
        self.document()
        self.fail_the_list()
        self.document()
        self.broker.plane._last_good.clear()
        self.items()
        seen = self.broker.plane.reads_observed("example")
        self.assertEqual((seen["day"], seen["most_in_a_row"]), ({"fresh": 1, "cut": 0, "stale": 1, "failed": 1}, 2))
        self.assertEqual([r["outcome"] for r in seen["newest"]], ["failed", "stale", "fresh"])
        self.broker.plane._clock = lambda: self.now + broker.PLANE_READS_KEEP_SECONDS + 1
        self.assertEqual(self.broker.plane.reads_observed("example")["day"], {"fresh": 0, "cut": 0, "stale": 0, "failed": 0})


class Cut(test_broker.PlaneCase):
    def ask(self, **extra):
        return self.document(body=json.dumps({"projects": ["ACME"], "label": "ghost-ready", **extra}).encode())

    def test_the_cards_are_left_out_when_plane_is_too_slow_for_them(self):
        self.fake.fail[f"projects/{PROJECT}/intake-issues/"] = 504
        document = self.ask(keep=True)
        self.assertEqual((document["cut"], document["keep"]), (["keep"], False))
        self.assertNotIn("keep", document["projects"][0])
        self.assertEqual([i["id"] for i in document["projects"][0]["items"]], [ITEM_A, ITEM_D], "the ready items still go out")
        self.assertEqual(self.last_plane("plane_items")["cut"], "keep")
        self.assertEqual(self.broker.plane.reads_observed("example")["day"]["cut"], 1)

    def test_the_backlog_is_left_out_when_plane_is_too_slow_for_it(self):
        self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_B}/"] = 503    # an item only the backlog reads
        document = self.ask(backlog=True)
        self.assertEqual((document["cut"], document["groom"]), (["backlog"], False))
        for name in ("backlog", "backlog_more", "by_bot", "parts_closed", "refiles", "unlisted"):
            self.assertNotIn(name, document["projects"][0])
        self.assertEqual([i["id"] for i in document["projects"][0]["items"]], [ITEM_A, ITEM_D])

    def test_a_refusal_in_them_still_fails_the_read(self):
        self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_B}/"] = 403
        status, _ = self.items(body=json.dumps({"projects": ["ACME"], "label": "ghost-ready", "backlog": True}).encode())
        self.assertEqual(status, 502, "not slowness: the read fails, and with no list before it there is none to serve")

    def test_whats_slow(self):
        for reason, status, slow in (("deadline", 0, True), ("no_answer:TimeoutError", 0, True), ("get_members", 504, True), ("get_members", 429, True),
                                     ("get_members", 403, False), ("get_members", 404, False), ("not_a_list", 200, False)):
            self.assertIs(broker.plane_slow(broker.PlaneError(reason, status)), slow, (reason, status))


if __name__ == "__main__":
    unittest.main()
