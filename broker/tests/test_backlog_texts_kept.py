"""The backlog's texts are remembered as soon as they are read (broker.py `PlaneDesk._backlog`): with Plane slow, a round
that reads some texts and never reaches what blocks them still keeps every text it read, so the next round reads others.
What blocks a card is its own thing: not read is said, never guessed. The memory survives a restart.

2026-12-22, 15:08 PT: 6 of 2,937 open items had their text in the Plan, and the lead saw 4 of 63 cards on its lane:
a text went into memory only once its blockers were read too, and the blockers come last, so a slow Plane left nothing.

    python3 -m unittest discover -s broker/tests -p test_backlog_texts_kept.py -v
"""

import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
from test_groom_backlog import LEAD_LANE, NOW, Backlog, wid  # noqa: E402


class SlowPlane(Backlog):
    def slow(self, seconds: float = 1.0):
        """Every call to Plane takes `seconds` of the request's clock."""
        clock, plane = [0.0], self.plane

        def send(*args):
            clock[0] += seconds
            return plane(*args)
        self.clock = clock
        self.desk = broker.PlaneDesk(self.desk.sites, self.dir.name, send=send, clock=lambda: NOW, monotonic=lambda: clock[0])

    def round(self):
        self.clock[0] = 0.0
        return {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}

    def text_reads(self, start: int) -> set:
        return {call[1] for call in self.plane.calls[start:] if call[0] == "GET" and call[1].startswith("projects/")
                and "/work-items/" in call[1] and call[1].count("/") == 4}

    def test_a_slow_plane_that_never_reaches_the_blockers_still_keeps_every_text_it_read(self):
        for n in range(1, 81):
            self.plane.add(n)
        self.slow()
        first = self.round()
        read = {n for n, row in first.items() if "description_html" in row}
        self.assertTrue(read, "some texts are read")
        self.assertFalse(any(call[1].endswith("/relations/") for call in self.plane.calls), "the minute ran out before any blocker was read")
        self.assertEqual({key[1] for key in self.desk._backlog_texts}, {wid(n) for n in read}, "each text it read is remembered")
        before = len(self.plane.calls)
        second = self.round()
        self.assertTrue(read <= {n for n, row in second.items() if "description_html" in row}, "every text read the round before is there again")
        again = {n for n in read if any(c.endswith(f"/work-items/{wid(n)}/") for c in self.text_reads(before))}
        self.assertEqual(again, set(), "and none of them is read from Plane again")
        self.assertGreater(len([n for n, row in second.items() if "description_html" in row]), len(read), "the round reads others")

    def test_blockers_not_read_are_said_and_never_guessed(self):
        for n in range(1, 81):
            self.plane.add(n)
        self.slow()
        rows = self.round()
        for row in rows.values():
            if "description_html" in row:
                self.assertIn("blockers_read", row)
                if row["blockers_read"] is False:
                    self.assertNotIn("blocked_by", row, "no list that would say nothing blocks it")
        self.plane.blocked[wid(2)] = [wid(1)]
        self.clock[0] = 0.0
        self.desk._monotonic = lambda: 0.0          # Plane is quick again: the blockers are read
        quick = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual((quick[2]["blockers_read"], quick[2]["blocked_by"]), (True, [1]))
        self.assertEqual((quick[3]["blockers_read"], quick[3]["blocked_by"]), (True, []))

    def test_the_lead_s_lane_is_read_first_and_kept(self):
        for n in range(1, 61):
            self.plane.add(n)
        for n in range(61, 71):
            self.plane.add(n, labels=[LEAD_LANE])
        self.slow()
        rows = self.round()
        self.assertTrue(all("description_html" in rows[n] for n in range(61, 61 + min(10, broker.MAX_PLANE_LEAD_TEXTS))))
        self.assertTrue(all(("example", wid(n)) in self.desk._backlog_texts for n in range(61, 71) if "description_html" in rows[n]))

    def test_the_memory_survives_a_restart_and_a_damaged_entry_is_read_again(self):
        """Through its own file's store (broker.py `texts_file`, PlaneTextsRecord)."""
        for n in range(1, 21):
            self.plane.add(n)
        self.items(backlog=True, offset=0)
        record = broker.PlaneTextsRecord(self.desk)
        kept = json.loads(json.dumps(record.snapshot(NOW)))
        self.assertTrue(kept["texts"])
        kept["texts"][0][3] = 7                     # a text that is not one
        again = broker.PlaneDesk(self.desk.sites, self.dir.name, send=self.plane, clock=lambda: NOW, monotonic=lambda: 0.0)
        self.assertEqual(broker.PlaneTextsRecord(again).restore(kept, NOW), len(kept["texts"]) - 1)
        self.desk = again
        before = len(self.plane.calls)
        rows = {row["sequence_id"]: row for row in self.items(backlog=True, offset=0)["projects"][0]["backlog"]}
        self.assertEqual(len(self.text_reads(before)), 1, "only the damaged one is read again")
        self.assertTrue(all("description_html" in row for row in rows.values()))

    def test_one_log_line_a_round(self):
        lines = []
        for n in range(1, 21):
            self.plane.add(n)
        self.desk.log = lambda **fields: lines.append(fields)
        self.items(backlog=True, offset=0)
        (line,) = [f for f in lines if f.get("event") == "plane_backlog_texts"]
        self.assertEqual((line["business"], line["asked"], line["read"], line["remembered"]), ("example", 20, 20, 20))
        self.assertIn("seconds", line)


if __name__ == "__main__":
    unittest.main()


class PagedPlane:
    """A project's whole list as Plane pages it: 500 a page, cursors `500:N:0`, `total_count`, each page taking `wait` seconds."""

    def __init__(self, total: int, wait: float = 0.0):
        import threading
        self.total, self.wait, self.calls, self.lock, self.now, self.most = total, wait, [], threading.Lock(), 0, 0
        self.bad_count = False

    def __call__(self, method, url, headers, body, timeout):
        import time
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route, _, query = path.partition("?")
        params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
        with self.lock:
            self.calls.append(query)
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            time.sleep(self.wait)
            page = int(params.get("cursor", "500:0:0").split(":")[1])
            rows = [{"id": wid(n), "sequence_id": n} for n in range(page * 500 + 1, min(self.total, page * 500 + 500) + 1)]
            more = (page + 1) * 500 < self.total
            return 200, json.dumps({"results": rows, "total_count": self.total + (1 if self.bad_count else 0), "next_page_results": more,
                                    "next_cursor": f"500:{page + 1}:0" if more else None}).encode()
        finally:
            with self.lock:
                self.now -= 1


class Pages(unittest.TestCase):
    def desk(self, plane):
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": "https://plane.example.test", "workspace": "acme",
                                                                                 "web": "https://plane.example"}}}), {"example"})
        return broker.PlaneDesk(sites, "", send=plane, clock=lambda: NOW)

    def read(self, desk, plane):
        site = desk.sites["example"]
        return desk._all_pages(site, "token", "projects/p/work-items/?per_page=500&order_by=created_at&fields=id", 10 ** 9, pages=broker.PLANE_LIST_PAGES)

    def test_eleven_pages_four_at_a_time_in_order(self):
        """Plane's log, 2026-12-22 16:17 PT: eleven pages of 500, ~2.4 s each, one after another (28 s). Page one, then
        the rest four at a time: 4 turns of a page each (~10 s at 2.4 s a page). Here a page takes 0.2 s."""
        import time
        plane = PagedPlane(5200, wait=0.2)
        started = time.monotonic()
        rows = self.read(self.desk(plane), plane)
        took = time.monotonic() - started
        self.assertEqual([r["sequence_id"] for r in rows], list(range(1, 5201)), "every item once, in Plane's order")
        self.assertEqual(len(plane.calls), 11)
        self.assertEqual(plane.most, broker.PLANE_PAGE_WORKERS)
        self.assertLess(took, 11 * 0.2 * 0.75, "not one page after another")

    def test_pages_that_do_not_add_up_are_read_again_one_after_another(self):
        plane = PagedPlane(1200)
        plane.bad_count = True
        rows = self.read(self.desk(plane), plane)
        self.assertEqual(len(rows), 1200)
        self.assertEqual(plane.calls.count(plane.calls[0]), 2, "the first page asked again, by the old way")

    def test_one_page_is_one_call(self):
        plane = PagedPlane(300)
        self.assertEqual(len(self.read(self.desk(plane), plane)), 300)
        self.assertEqual(len(plane.calls), 1)


class OwnFile(unittest.TestCase):
    def test_the_texts_have_a_file_of_their_own_and_the_state_file_says_when_it_is_too_large(self):
        import tempfile
        import state
        with tempfile.TemporaryDirectory() as directory:
            desk = broker.PlaneDesk({}, "")
            desk._backlog_texts[("example", wid(1))] = {"updated_at": "2026-12-22T00:00:00Z", "description_html": "<p>x</p>", "truncated": False,
                                                       "written_by": [], "blocked_by": None}
            fake = type("B", (), {"plane": desk, "clock": staticmethod(lambda: NOW), "log": staticmethod(lambda **f: None)})()
            texts = broker.texts_file(fake, directory)
            self.assertTrue(texts.write_once())
            self.assertTrue(os.path.exists(os.path.join(directory, broker.PLANE_TEXTS_FILE)))
            self.assertFalse(os.path.exists(os.path.join(directory, state.STATE_NAME)), "nothing in state.json")
            again = broker.PlaneDesk({}, "")
            fake.plane = again
            self.assertEqual(broker.texts_file(fake, directory).load(), {"plane_texts": 1, "plane_held": 0})
            with open(os.path.join(directory, broker.PLANE_TEXTS_FILE), "w") as handle:
                handle.write("{damaged")
            fake.plane = broker.PlaneDesk({}, "")
            self.assertEqual(broker.texts_file(fake, directory).load(), {}, "damaged: nothing kept, read again from Plane")
            lines = []
            small = state.StateFile(directory, {"x": type("S", (), {"snapshot": lambda self, now: {"a": "b" * 100}, "restore": lambda self, d, n: 0})()},
                                    log=lambda **f: lines.append(f), name="small.json", max_bytes=50)
            self.assertFalse(small.write_once())
            self.assertFalse(small.write_once())
            self.assertEqual([(l["result"], l["file"]) for l in lines], [("too_large", "small.json")], "said once for that state")
            self.assertGreater(lines[0]["bytes"], 50)


class Held(Backlog):
    """What a ghost's account holds (`_held`: `given_at` and the system's own `held_html`), 2026-12-22: 40 a round, in
    memory alone, and a text not read threw `given_at` away; 571 waited, and `idle_ghost` needs `given_at` to be sure."""

    def setUp(self):
        super().setUp()
        from test_groom_backlog import VECTOR
        self.vector = VECTOR

    def rows(self):
        accounts = {"ghosts": "ghosts@ghosts.acme.invalid", "vector": "vector@ghosts.acme.invalid"}
        return {row["sequence_id"]: row for row in self.desk.items("example", ("ACME",), "ghost-ready", accounts=accounts, start=("ghosts",),
                                                                   backlog=True, offset=0)["projects"][0]["backlog"]}

    def test_more_than_forty_a_round_while_time_allows(self):
        for n in range(1, 61):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[self.vector])
        rows = self.rows()
        self.assertEqual(sum(1 for row in rows.values() if "given_at" in row), 60)

    def test_given_at_is_kept_when_the_text_could_not_be_read(self):
        self.plane.add(1, system=True, key="finding/ab1/20261220", assignees=[self.vector])
        real, real_held, inside = self.desk._get, self.desk._held, []

        def get(site, token, path, deadline, *a, **k):
            if inside and path.endswith("?fields=id,description_html"):
                raise broker.PlaneError("slow")
            return real(site, token, path, deadline, *a, **k)

        def held(*a, **k):
            inside.append(1)            # only inside `_held` (read first now, before the texts, and again after them)
            try:
                return real_held(*a, **k)
            finally:
                inside.pop()
        self.desk._get, self.desk._held = get, held
        row = self.rows()[1]
        self.assertEqual(row.get("given_at"), "", "who gave it is known")
        self.assertNotIn("held_html", row, "the text is not, and is never taken for an empty one")

    def test_a_text_not_read_is_asked_again_after_the_rest(self):
        for n in (1, 2):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[self.vector])
        real, real_held, inside, slow = self.desk._get, self.desk._held, [], {wid(1)}

        def get(site, token, path, deadline, *a, **k):
            if inside and path.endswith("?fields=id,description_html") and any(w in path for w in slow):
                raise broker.PlaneError("slow")
            return real(site, token, path, deadline, *a, **k)

        def held(*a, **k):
            inside.append(1)            # only inside `_held` (read first now, before the texts, and again after them)
            try:
                return real_held(*a, **k)
            finally:
                inside.pop()
        self.desk._get, self.desk._held = get, held
        said = lambda n: self.desk._held_texts[("example", wid(n))][1]
        self.rows()
        self.assertEqual((said(1), said(2)), (None, "<p>Text of 2.</p>"), "one slow answer")
        self.plane.add(3, system=True, key="finding/ab3/20261220", assignees=[self.vector])
        slow.clear()
        before = len(self.plane.calls)
        rows = self.rows()
        self.assertEqual(said(1), "<p>Text of 1.</p>", "asked again, the item unchanged")
        self.assertEqual(rows[1]["given_at"], "")
        texts = lambda calls: [c[1] for c in calls if "fields=id,description_html" in str(c[2]) and c[1].rstrip("/").endswith(tuple(wid(n) for n in (1, 2, 3)))]
        asked = texts(self.plane.calls[before:])
        order = list(dict.fromkeys(next(n for n in (1, 2, 3) if wid(n) in path) for path in asked))
        self.assertEqual(order, [3, 1], "the new one first (its probe reads it too), the one asked again last; 2 is kept")
        before = len(self.plane.calls)
        self.rows()
        self.assertFalse([path for path in texts(self.plane.calls[before:]) if wid(1) in path], "read now: kept until it changes")

    def test_a_second_slow_answer_keeps_what_the_first_said(self):
        self.plane.add(1, system=True, key="finding/ab1/20261220", assignees=[self.vector])
        self.rows()
        first = self.desk._held_texts[("example", wid(1))]
        self.desk._held_texts[("example", wid(1))] = (first[0], None, False, first[3])
        real, real_held, inside = self.desk._get, self.desk._held, []

        def get(site, token, path, deadline, *a, **k):
            if inside and path.endswith("?fields=id,description_html"):
                raise broker.PlaneError("slow")
            return real(site, token, path, deadline, *a, **k)

        def held(*a, **k):
            inside.append(1)            # only inside `_held` (read first now, before the texts, and again after them)
            try:
                return real_held(*a, **k)
            finally:
                inside.pop()
        self.desk._get, self.desk._held = get, held
        self.assertEqual(self.rows()[1]["given_at"], "", "asked again, slow again: who gave it is still known")
        self.assertIsNone(self.desk._held_texts[("example", wid(1))][1], "and the text is still not taken for an empty one")

    def test_held_items_are_read_first_when_the_texts_alone_would_fill_the_request(self):
        """2026-12-22: the backlog's texts used the request's minute down to their margin, and `_held`, last, started
        with less than that left: no held item was read in any round. A stand-in Plane at 0.1 s a call, 400 texts that
        alone would fill the request, and 30 held items: every one is read, in the first slice, and the line says so."""
        for n in range(1, 401):
            self.plane.add(n)
        for n in range(401, 431):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[self.vector])
        clock, plane, lines = [0.0], self.plane, []

        def send(*args):
            clock[0] += 0.1
            return plane(*args)
        self.desk = broker.PlaneDesk(self.desk.sites, self.dir.name, send=send, clock=lambda: NOW, monotonic=lambda: clock[0])
        self.desk.log = lambda **fields: lines.append(fields)
        rows = self.rows()
        (line,) = [f for f in lines if f.get("event") == "plane_backlog_texts"]
        self.assertLess(sum(1 for n in range(1, 401) if "description_html" in rows[n]), 400, "the texts alone fill the request")
        self.assertEqual(sum(1 for n in range(401, 431) if "given_at" in rows[n]), 30, "every held item is read")
        self.assertEqual(sum(1 for n in range(401, 431) if "held_html" in rows[n]), 30)
        self.assertEqual((line["held"], line["held_read"], line["held_first"], line["held_given"], line["held_unknown"]), (30, 30, 30, 30, 0))
        self.assertGreaterEqual(line["held_asked"], 30)

    def test_the_first_slice_ends_and_the_rest_is_read_after_the_texts(self):
        for n in range(1, 41):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[self.vector])
        lines = []
        self.desk.log = lambda **fields: lines.append(fields)
        with unittest.mock.patch.object(broker, "PLANE_HELD_FIRST_SECONDS", 0.0):
            rows = self.rows()
        (line,) = [f for f in lines if f.get("event") == "plane_backlog_texts"]
        self.assertEqual(sum(1 for row in rows.values() if "given_at" in row), 40, "none in a slice of nothing; all after the texts")
        self.assertEqual((line["held_first"], line["held_read"], line["held_given"]), (0, 40, 40))

    def test_the_held_memory_survives_a_restart(self):
        import tempfile
        for n in (1, 2):
            self.plane.add(n, system=True, key=f"finding/ab{n}/20261220", assignees=[self.vector])
        self.rows()
        with tempfile.TemporaryDirectory() as directory:
            fake = type("B", (), {"plane": self.desk, "clock": staticmethod(lambda: NOW), "log": staticmethod(lambda **f: None)})()
            self.assertTrue(broker.texts_file(fake, directory).write_once())
            again = broker.PlaneDesk(self.desk.sites, self.dir.name, send=self.plane, clock=lambda: NOW, monotonic=lambda: 0.0)
            fake.plane = again
            self.assertEqual(broker.texts_file(fake, directory).load()["plane_held"], 2)
        self.desk = again
        before = len(self.plane.calls)
        rows = self.rows()
        self.assertEqual([rows[n]["given_at"] for n in (1, 2)], ["", ""])
        self.assertFalse(any(c[1].endswith("/activities/") for c in self.plane.calls[before:] if wid(1) in c[1] or wid(2) in c[1]
                             if not c[1].startswith("work-items/")), "from the kept memory")
