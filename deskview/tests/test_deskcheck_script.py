"""The desk's end-to-end check script (deskview/check/deskcheck.py): when it
is due, what it says about the call's prep pages, its report to the lead,
and the steps against a stand-in page (no browser)."""

from __future__ import annotations

import datetime as dt
import os
import sys
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "check"))

import deskcheck  # noqa: E402

UTC = dt.timezone.utc
PACIFIC = ZoneInfo("America/Los_Angeles")


def at(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


class Reach(unittest.TestCase):
    """2026-12-17 and 18: the view refused the check's first connection while the lab counted it up and ready."""

    def test_a_view_that_answers_on_a_later_try_is_no_failure(self):
        tries, waits = [], []

        def attempt():
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionRefusedError("net::ERR_CONNECTION_REFUSED")
            return "signed in"
        self.assertEqual(deskcheck.reach(attempt, sleep=waits.append), "signed in")
        self.assertEqual((len(tries), waits), (3, [deskcheck.REACH_WAIT_SECONDS] * 2))

    def test_one_that_stays_away_is_still_a_failure(self):
        waits = []

        def attempt():
            raise deskcheck.CheckError("the view did not sign the check in (403: not signed in)")
        with self.assertRaises(deskcheck.CheckError):
            deskcheck.reach(attempt, sleep=waits.append)
        self.assertEqual(len(waits), deskcheck.REACH_TRIES - 1, "about a minute in all, well inside the 20 minutes between runs")


class When(unittest.TestCase):
    def test_nightly_in_the_first_twenty_minutes_after_three_pacific(self):
        # 03:05 Pacific in December is 11:05 UTC.
        self.assertEqual(deskcheck.due(at("2026-12-09T11:05:00Z"), PACIFIC, "03:00", []), ("nightly", None))
        self.assertEqual(deskcheck.due(at("2026-12-09T11:00:00Z"), PACIFIC, "03:00", []), ("nightly", None))
        self.assertEqual(deskcheck.due(at("2026-12-09T11:20:00Z"), PACIFIC, "03:00", []), ("", None))
        self.assertEqual(deskcheck.due(at("2026-12-09T10:59:00Z"), PACIFIC, "03:00", []), ("", None))

    def test_one_run_in_three_lands_in_the_calls_window(self):
        call = [{"at": "2026-12-09T21:00:00Z"}]
        # Every 20 minutes: exactly one run is 40 to 60 minutes before the call.
        runs = [at("2026-12-09T19:55:00Z") + dt.timedelta(minutes=20 * i) for i in range(6)]
        due = [r for r in runs if deskcheck.due(r, PACIFIC, "03:00", call)[0] == "pre_call"]
        self.assertEqual(due, [at("2026-12-09T20:15:00Z")])
        self.assertEqual(deskcheck.due(due[0], PACIFIC, "03:00", call), ("pre_call", at("2026-12-09T21:00:00Z")))

    def test_a_call_wins_over_the_night(self):
        call = [{"at": "2026-12-09T11:50:00Z"}]
        self.assertEqual(deskcheck.due(at("2026-12-09T11:05:00Z"), PACIFIC, "03:00", call)[0], "pre_call")

    def test_a_calendar_item_without_a_time_is_left_out(self):
        self.assertEqual(deskcheck.due(at("2026-12-09T20:15:00Z"), PACIFIC, "03:00", [{"at": "soon"}, {}, "x"]), ("", None))


class AfterAStart(unittest.TestCase):
    """2026-12-24: an always-on desk ran for 15 hours with a screen no page could show, and the first to see it was the
    person who needed it. The night's run had asked the view while it still showed the other desk, heard "away" and passed."""

    def test_one_run_or_two_look_after_every_start(self):
        began = at("2026-12-09T20:00:00Z")
        for late in range(0, 1200, 7):
            runs = [began + dt.timedelta(seconds=late + 1200 * i) for i in range(5)]
            kinds = [deskcheck.due(r, PACIFIC, "03:00", [], (r - began).total_seconds())[0] for r in runs]
            self.assertIn(kinds.count("after_start"), (1, 2), late)

    def test_a_desk_up_for_long_or_that_does_not_say_is_left_alone(self):
        for up_s in (None, 5, 23 * 60, 90000):
            self.assertEqual(deskcheck.due(at("2026-12-09T20:00:00Z"), PACIFIC, "03:00", [], up_s), ("", None))

    def test_a_call_and_the_night_win(self):
        self.assertEqual(deskcheck.due(at("2026-12-09T11:05:00Z"), PACIFIC, "03:00", [], 300)[0], "nightly")
        self.assertEqual(deskcheck.due(at("2026-12-09T20:15:00Z"), PACIFIC, "03:00", [{"at": "2026-12-09T21:00:00Z"}], 300)[0], "pre_call")

    def test_the_view_is_asked_again_until_it_has_found_the_desk(self):
        said = [{"state": "away"}, {"state": "away"}, {"state": "starting", "up_s": 200}]

        class View:
            def api(self, _method, _path):
                return {"status": 200, "data": {"desk": said.pop(0)}}
        waits = []
        self.assertEqual(deskcheck.desk_now(View(), True, sleep=waits.append)["up_s"], 200)
        self.assertEqual(len(waits), 2)
        said[:] = [{"state": "away"}]
        self.assertEqual(deskcheck.desk_now(View(), False, sleep=waits.append), {"state": "away"}, "the workflow's desk: away is its answer")

    def test_its_report_says_when(self):
        results = [{"step": "view", "result": "failed", "why": "no picture on the screen within 15 s"}]
        self.assertIn("after the desk's last start", deskcheck.report_text("after_start", None, results, PACIFIC))
        now = at("2026-12-09T20:00:00Z")
        self.assertNotEqual(deskcheck.report_key("after_start", None, now), deskcheck.report_key("after_start", None, now + dt.timedelta(hours=1)),
                            "a second start on one day is said too")


class Prep(unittest.TestCase):
    CALL = at("2026-12-09T21:00:00Z")

    def test_both_pages_pinned_and_fresh(self):
        pages = [{"name": "call-demo", "pinned": True, "updated_at": "2026-12-09T20:01:00Z"},
                 {"name": "call-prep", "pinned": True, "updated_at": "2026-12-09T20:21:00Z"},
                 {"name": "other", "pinned": False, "updated_at": "2026-01-01T00:00:00Z"}]
        self.assertEqual(deskcheck.prep_findings(pages, self.CALL), [])

    def test_the_newest_page_of_a_name_counts(self):
        pages = [{"name": "call-demo", "pinned": True, "updated_at": "2026-12-09T20:01:00Z"},
                 {"name": "call-demo", "pinned": False, "updated_at": "2026-12-02T20:01:00Z"},
                 {"name": "call-prep", "pinned": True, "updated_at": "2026-12-09T20:21:00Z"}]
        self.assertEqual(deskcheck.prep_findings(pages, self.CALL), [])

    def test_what_is_wrong_is_said(self):
        pages = [{"name": "call-demo", "pinned": False, "updated_at": "2026-12-08T20:00:00Z"}]
        found = deskcheck.prep_findings(pages, self.CALL)
        self.assertEqual(found, ["the page call-demo is not pinned",
                                 "the page call-demo was not updated for this call (last 2026-12-08T20:00:00Z)",
                                 "the page call-prep does not exist"])


class Report(unittest.TestCase):
    def test_the_report_names_each_failed_step_and_the_call(self):
        results = [{"step": "view", "result": "ok"}, {"step": "seat", "result": "failed", "why": "VECTOR's seat is signed_out"},
                   {"step": "paste", "result": "not_checked", "why": "a call is on"}]
        text = deskcheck.report_text("pre_call", at("2026-12-09T21:00:00Z"), results, PACIFIC)
        self.assertIn("before the call at 13:00 PST (2026-12-09T21:00:00Z)", text)
        self.assertIn("- seat: VECTOR's seat is signed_out", text)
        self.assertIn("Passed: view.", text)
        self.assertNotIn("paste", text)
        self.assertLessEqual(len(text), 1500)

    def test_one_report_per_night_and_per_call(self):
        now = at("2026-12-09T11:05:00Z")
        self.assertEqual(deskcheck.report_key("nightly", None, now), deskcheck.report_key("nightly", None, at("2026-12-09T11:15:00Z")))
        self.assertNotEqual(deskcheck.report_key("nightly", None, now), deskcheck.report_key("nightly", None, at("2026-12-10T11:05:00Z")))
        self.assertRegex(deskcheck.report_key("pre_call", at("2026-12-09T21:00:00Z"), now), r"^[0-9a-f]{32}$")


class FakeLocator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    def count(self):
        return 1 if self.selector in self.page.present else 0

    def is_visible(self):
        return self.count() > 0

    def bounding_box(self):
        return {"x": 0, "y": 0, "width": 100, "height": 100}


class FakeMouse:
    def click(self, *_a):
        pass


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    def type(self, text, delay=0):
        self.page.typed = text


class FakePlaywrightPage:
    def __init__(self):
        self.present = {"#screen canvas", "#wheel"}
        self.typed = ""
        self.clicks = []
        self.clipboard, self.box = True, ""
        self.at_wheel, self.wheel_works = False, True
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard(self)

    def goto(self, _url):
        pass

    def click(self, selector):
        self.clicks.append(selector)
        if selector == "#wheel" and self.wheel_works:
            self.at_wheel = not self.at_wheel

    def locator(self, selector):
        return FakeLocator(self, selector)

    def evaluate(self, script, *_a):
        return self.at_wheel if "'wheel'" in script else self.clipboard

    def fill(self, _selector, text):
        self.box = text

    def press(self, _selector, _key):
        self.typed = self.box


class FakePage(deskcheck.Page):
    """deskcheck.Page without its browser: a stand-in view and a stand-in screen behind it."""

    def __init__(self, desk_state="ready", open_status=200, seat="signed_in", read_ok=True, pages=None):
        self.view = "http://deskview"
        self.page = FakePlaywrightPage()
        self.desk_state, self.open_status, self.seat, self.read_ok = desk_state, open_status, seat, read_ok
        self.pages = pages or []
        self.loads_after, self.reads = 0, 0      # the desk's check page takes keys from this many reads on (None: an older desk, which never says)
        self.picture = {"w": 1920, "h": 1080, "colours": 3}      # an empty check page: the same before and after
        self.calls = []

    def api(self, method, path, body=None):
        self.calls.append((method, path))
        if path == "/api/me":
            return {"status": 200, "data": {"check": True, "role": "member"}}
        if path == "/api/desk":
            return {"status": 200, "data": {"desk": {"state": self.desk_state}}}
        if path == "/api/check/open":
            return {"status": self.open_status, "data": {"ok": self.open_status == 200, **({"error": "a call is on"} if self.open_status == 409 else {})}}
        if path == "/api/check/read":
            self.reads += 1
            loaded = self.loads_after is None or self.reads > self.loads_after
            if not loaded:
                self.page.typed = ""      # typed into a tab whose page was not there: lost
            return {"status": 200, "data": {"text": self.page.typed if self.read_ok else "", **({} if self.loads_after is None else {"loaded": loaded})}}
        if path == "/api/check/seat":
            return {"status": 200, "data": {"seat": self.seat}}
        if path == "/api/pages":
            return {"status": 200, "data": {"pages": self.pages}}
        return {"status": 200, "data": {"ok": True}}

    def frame(self):
        return self.picture


class Steps(unittest.TestCase):
    def setUp(self):
        self._print = deskcheck.print if hasattr(deskcheck, "print") else None
        deskcheck.print = lambda *a, **k: None
        for name, short in (("READ_BACK_SECONDS", 1), ("OLD_DESK_SECONDS", 0), ("DESK_WAIT_SECONDS", 0)):
            self.addCleanup(setattr, deskcheck, name, getattr(deskcheck, name))
            setattr(deskcheck, name, short)

    def tearDown(self):
        del deskcheck.print

    def results(self, page, kind="nightly", call=None, always_on=True):
        return {r["step"]: (r["result"], r.get("why", "")) for r in deskcheck.run_steps(page, kind, call, always_on)}

    def test_every_step_passes_on_a_good_desk(self):
        page = FakePage()
        got = self.results(page)
        self.assertEqual({k: v[0] for k, v in got.items()}, {"view": "ok", "wheel": "ok", "paste": "ok", "hand_back": "ok", "seat": "ok"})
        self.assertTrue(page.page.typed.startswith("deskcheck-"))
        self.assertEqual(page.page.clicks, ["#wheel", "#wheel"], "taken, then handed back")
        self.assertIn(("POST", "/api/check/close"), page.calls, "the window is closed")

    def test_nothing_is_typed_before_the_desks_check_page_has_loaded(self):
        """2026-12-26, on a good desk: the tab was open, its page came a moment later, and the line typed in between was lost.
        The empty page then looked the same before and after the wheel was handed back, and that failed as well."""
        page = FakePage()
        page.loads_after = 3
        got = {r["step"]: r for r in deskcheck.run_steps(page, "nightly", None, True)}
        self.assertEqual({k: v["result"] for k, v in got.items()}, {"view": "ok", "wheel": "ok", "paste": "ok", "hand_back": "ok", "seat": "ok"})
        self.assertGreaterEqual(got["paste"]["page_s"], 0.6, "the log says how long the page took")

    def test_a_check_page_that_never_loads_says_that(self):
        page = FakePage()
        page.loads_after = 10 ** 6
        page.window_loaded = lambda: deskcheck.Page.window_loaded(page, 0.3)
        got = self.results(page)
        self.assertEqual(got["paste"], ("failed", "the desk's check page did not load within 0 s"))
        self.assertEqual(got["hand_back"][0], "ok", "the wheel still goes back")

    def test_a_desk_that_does_not_say_whether_its_page_has_loaded(self):
        page = FakePage()
        page.loads_after = None
        paste = next(r for r in deskcheck.run_steps(page, "nightly", None, True) if r["step"] == "paste")
        self.assertEqual(paste["result"], "ok")
        self.assertNotIn("page_s", paste)

    def test_a_wheel_the_page_does_not_take_fails(self):
        page = FakePage()
        page.page.wheel_works = False
        page.at_the_wheel = lambda on: deskcheck.Page.at_the_wheel(page, on, 0.3)
        got = self.results(page)
        self.assertEqual(got["wheel"], ("failed", "the page did not take the wheel within 0 s"))
        self.assertEqual(got["paste"][0], "not_checked")

    def test_the_pages_own_paste_when_it_has_one(self):
        page = FakePage()
        page.page.present.add("#paste")
        page.read_ok = False
        got = self.results(page)
        self.assertIn("#paste", page.page.clicks)
        self.assertEqual(got["paste"][0], "failed")
        self.assertIn("pasted", got["paste"][1])

    def test_the_pages_own_box_where_the_browser_gives_no_clipboard(self):
        # The lab's check reaches the view at a plain http address: no page has a clipboard there (2026-12-24).
        page = FakePage()
        page.page.present.add("#paste")
        page.page.clipboard = False
        self.assertEqual(self.results(page)["paste"][0], "ok")
        self.assertTrue(page.page.typed.startswith("deskcheck-"))

    def test_a_signed_out_seat_fails(self):
        got = self.results(FakePage(seat="signed_out"))
        self.assertEqual(got["seat"][0], "failed")
        self.assertIn("signed_out", got["seat"][1])

    def test_a_call_on_the_desk_is_not_checked_not_failed(self):
        got = self.results(FakePage(open_status=409))
        self.assertEqual(got["wheel"], ("not_checked", "a call is on"))
        self.assertNotIn("failed", {v[0] for v in got.values()})

    def test_the_workflow_desk_between_calls_is_not_a_failure(self):
        got = self.results(FakePage(desk_state="away"), always_on=False)
        self.assertEqual(got["view"][0], "ok")
        self.assertEqual({got[s][0] for s in deskcheck.DESK_STEPS}, {"not_checked"})

    def test_the_service_desk_not_running_is_a_failure(self):
        got = self.results(FakePage(desk_state="away"), always_on=True)
        self.assertEqual(got["view"], ("failed", "VECTOR's desk is not running"))

    def test_before_a_call_the_prep_pages_are_checked(self):
        call = at("2026-12-09T21:00:00Z")
        got = self.results(FakePage(pages=[{"name": "call-demo", "pinned": True, "updated_at": "2026-12-09T20:01:00Z"}]), "pre_call", call)
        self.assertEqual(got["prep"], ("failed", "the page call-prep does not exist"))


if __name__ == "__main__":
    unittest.main()
