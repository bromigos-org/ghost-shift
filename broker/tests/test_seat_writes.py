"""VECTOR's seat labels, links and files a company's tracker items
(seatwrites.py; docs/plane.md, "VECTOR's seat's writes"): taken
from the session store as the relay writer, made through the broker's own
Plane and Linear clients in the shapes the tick's updates and creates take
(the broker's own parsers, here too), keyed by the seat's key, capped per
company, each one log line `by: vector` without a label, an address or a
word. Against stand-ins for the trackers' clients and the store.

    python3 -m unittest discover -s broker/tests -v
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import seatwrites as SW  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sessions"))
import seattracker  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
WRITE_ID = "stw_" + "0a" * 12
ITEM = "66666666-6666-4666-8666-66666666666b"
TEAM = "77777777-7777-4777-8777-777777777771"
ISSUE = "https://github.com/example-org/control/issues/2482"


class TrackerError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Desk:
    """A tracker client as the writer sees it: updates and creates kept, answers as told."""

    def __init__(self, business="example", update=None, create=None):
        self.sites = {business: object()}
        self.updated, self.created = [], []
        self.update_answer = update or {"result": "posted", "why": "ok", "links": "ok", "state": "none", "ready": "ok"}
        self.create_answer = create or {"result": "created", "why": "", "id": ITEM, "ref": "ACME-41", "url": "https://plane.example/ACME-41"}
        self.raise_reason = None

    def updates(self, business, updates):
        if self.raise_reason:
            raise TrackerError(self.raise_reason)
        self.updated.extend(updates)
        return [dict(self.update_answer, item=u["item"], key=u["key"]) for u in updates]

    def create(self, business, items, allowance):
        self.created.append((items, allowance))
        if allowance <= 0 and self.create_answer.get("result") != "present" and not str(self.create_answer.get("why")).startswith("ask_"):
            return [{"key": i["key"], "result": "refused", "why": "daily_cap"} for i in items]
        return [dict(self.create_answer, key=i["key"]) for i in items]

    def team_id(self, business, key):
        return TEAM if key == "ENG" else None


class Store:
    """The store's writers' port as the writer sees it: writes waiting, outcomes kept."""

    def __init__(self, writes=None, status=200):
        self.writes, self.status, self.sent = list(writes or []), status, []

    def __call__(self, method, path, business, body=None):
        self.sent.append((method, path, business, body))
        if method == "GET":
            writes, self.writes = self.writes, []
            return self.status, ({"schema": 1, "writes": writes} if self.status == 200 else None)
        return 200, {"schema": 1, "status": "kept"}


class Case(unittest.TestCase):
    def setUp(self):
        self.plane, self.linear = Desk(), Desk()
        self.lines = []
        self.creates = broker.CreateBudget(limit=3)
        self.writer = self.make()

    def make(self, store=None):
        return SW.SeatWriter({"plane": (self.plane, TrackerError), "linear": (self.linear, TrackerError)}, broker.parse_plane_updates,
                             broker.parse_create_request, self.creates, store or Store(), ["example"], log=lambda **f: self.lines.append(f))

    def label(self, tracker="plane", **more):
        args = {"key": KEY, "ref": "ACME-8", "label": "docs", "reason": "Only the docs change.", "tracker": tracker,
                "project": "ACME" if tracker == "plane" else "ENG", "item": ITEM, **more}
        return self.writer.answer("example", "label", args)


class Label(Case):
    def test_plane_by_its_ref_with_a_comment_that_says_who_and_why(self):
        self.assertEqual(self.label(), {"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "label": "ok"}})
        (update,) = self.plane.updated
        self.assertEqual((update["project"], update["item"], update["key"], update["ready"]), ("ACME", "ref:ACME-8", f"seat/{KEY}", "docs"))
        self.assertEqual(update["text"], "Labelled \"docs\" by VECTOR (the coordinator's seat): Only the docs change.")
        self.assertEqual(self.linear.updated, [])

    def test_linear_by_its_own_id_in_its_team(self):
        self.assertEqual(self.label("linear")["status"], "ok")
        (update,) = self.linear.updated
        self.assertEqual((update["project"], update["item"], update["ready"]), (TEAM, ITEM, "docs"))
        self.assertEqual(self.label("linear", project="NOPE"), {"status": "refused", "why": "project: no team NOPE in the business's Linear"})

    def test_the_same_key_again_is_the_same_write(self):
        self.plane.update_answer = {"result": "present", "why": "known"}
        self.assertEqual(self.label(), {"status": "ok", "data": {"result": "present", "ref": "ACME-8"}})

    def test_a_label_the_tracker_lacks_is_refused_never_made(self):
        self.plane.update_answer = dict(self.plane.update_answer, ready="no_label")
        answer = self.label()
        self.assertEqual(answer["status"], "refused")
        self.assertIn("found, never made", answer["why"])

    def test_a_label_that_starts_or_holds_work_is_never_the_seats(self):
        for name in ("ghost-ready", "queued", "needs-owner", "shipping:pin"):
            self.assertEqual(self.label(label=name)["status"], "refused", name)
        self.assertEqual(self.plane.updated, [])

    def test_a_tracker_that_fails_says_so(self):
        self.plane.update_answer = {"result": "failed", "why": "comment_503"}
        self.assertEqual(self.label(), {"status": "failed", "why": "comment_503"})
        self.plane.update_answer = {"result": "failed", "why": "no_item_for_key"}
        self.assertEqual(self.label()["status"], "refused")
        self.plane.raise_reason = "no_token"
        self.assertEqual(self.label(), {"status": "failed", "why": "no_plane_token"})

    def test_labels_links_and_priorities_have_no_count(self):
        self.assertEqual({self.label()["status"] for _ in range(300)}, {"ok"})
        self.assertFalse(hasattr(self.writer, "writes"), "nothing counts them, priorities neither")


class PriorityInLinear(Case):
    def test_said_plainly_and_nothing_written(self):
        said = self.writer.answer("example", "priority", {"key": KEY, "ref": "ENG-8", "tracker": "linear", "project": "ENG", "item": ITEM, "priority": "high", "reason": "x"})
        self.assertEqual((said["status"], self.linear.updated), ("refused", []))
        self.assertIn("live in Linear", said["why"])


class Order(Case):
    """An owner's "this first", "not now" or a priority (docs/sessions.md, "This first, not now")."""

    def order(self, order="this-first", tracker="plane", **more):
        args = {"key": KEY, "ref": "ACME-8", "order": order, "who": "Nick", "reason": "", "tracker": tracker, "project": "ACME", "item": ITEM, **more}
        return self.writer.answer("example", "order", args)

    def setUp(self):
        super().setUp()
        self.plane.update_answer = {"result": "posted", "why": "ok", "order": "ok"}

    def test_one_update_with_a_comment_that_says_whose_word_it_is(self):
        self.assertEqual(self.order(), {"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "order": "this-first"}})
        (update,) = self.plane.updated
        self.assertEqual((update["project"], update["item"], update["key"], update["order"], update["ready"], update["state"]),
                         ("ACME", "ref:ACME-8", f"order/{KEY}", "this-first", "", ""))
        self.assertEqual(update["text"], "Nick asked for this first. Only something an alarm says is broken goes before it.")
        self.order("high", reason="A customer waits.", key="f" * 32)
        self.assertEqual((self.plane.updated[-1]["order"], self.plane.updated[-1]["text"]), ("high", "Nick set its priority to high. Why: A customer waits."))

    def test_the_same_key_again_is_the_same_change_and_a_failure_says_so(self):
        self.plane.update_answer = {"result": "present", "why": "known"}
        self.assertEqual(self.order()["data"]["result"], "present")
        self.plane.update_answer = {"result": "posted", "why": "ok", "order": "failed_label"}
        self.assertEqual(self.order(), {"status": "failed", "why": "order_failed_label"})

    def test_a_word_there_is_not_and_an_item_in_linear_are_refused(self):
        for bad in ("first", "", None):
            self.assertEqual(self.order(bad)["status"], "refused", bad)
        self.assertIn("live in Linear", self.order(tracker="linear")["why"])
        self.assertEqual(self.order(who="")["status"], "refused")
        self.assertEqual((self.plane.updated, self.linear.updated), ([], []))

    def test_the_words_are_the_brokers(self):
        self.assertEqual(SW.ORDERS, broker.ORDER_WORDS)

    def test_the_seats_labels_never_say_it(self):
        for name in ("this-first", "Not-Now", "suggested:high"):
            self.assertEqual(self.writer.answer("example", "label", {"key": KEY, "ref": "ACME-8", "label": name, "tracker": "plane", "project": "ACME",
                                                                     "item": ITEM})["status"], "refused", name)


class Link(Case):
    def test_a_github_issue_linked_with_a_comment(self):
        args = {"key": KEY, "ref": "ACME-8", "url": ISSUE, "tracker": "plane", "project": "ACME", "item": ITEM}
        self.assertEqual(self.writer.answer("example", "link", args), {"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "links": "ok"}})
        (update,) = self.plane.updated
        self.assertEqual(update["links"], [{"title": "GitHub: example-org/control#2482", "url": ISSUE}])
        self.assertEqual(update["text"], "Linked to example-org/control#2482 on GitHub by VECTOR (the coordinator's seat).")
        self.assertEqual(self.writer.answer("example", "link", dict(args, url="https://evil.example/a/b/issues/1"))["status"], "refused")
        self.plane.update_answer = dict(self.plane.update_answer, links="failed_500")
        self.assertEqual(self.writer.answer("example", "link", dict(args, key="f" * 32)), {"status": "failed", "why": "link_failed_500"})


class File(Case):
    def args(self, **more):
        return {"key": KEY, "title": "Let the seat label items", "text": "Why: by hand today.\nDone when: tools exist.\nSize: medium.",
                "labels": ["docs"], "tracker": "plane", "project": "ACME", **more}

    def test_a_new_item_keyed_on_the_daily_allowance(self):
        answer = self.writer.answer("example", "file", self.args())
        self.assertEqual(answer, {"status": "ok", "data": {"result": "created", "ref": "ACME-41", "url": "https://plane.example/ACME-41", "project": "ACME"}})
        ((item,), allowance) = self.plane.created[0]
        self.assertEqual((item["key"], item["project"], allowance), (f"seat/{KEY}", "ACME", 1))
        self.assertEqual(item["labels"][:2], ["agent-filed", "docs"], "the broker's own shape: agent-filed first")
        self.assertTrue(item["text"].endswith("Filed directly by VECTOR (the coordinator's seat)."))
        self.assertEqual(len(self.creates._times["example"]), 1, "one of the business's daily creates")

    def test_present_costs_nothing_and_the_allowances_hold(self):
        self.plane.create_answer = {"result": "present", "why": "plane_has_it", "ref": "ACME-41", "url": None}
        self.assertEqual(self.writer.answer("example", "file", self.args())["data"]["result"], "present")
        self.assertEqual((self.creates._times["example"], self.writer.files.filed["example"]), ([], []))
        self.plane.create_answer = {"result": "created", "ref": "ACME-42", "url": None}
        self.assertEqual(self.writer.answer("example", "file", self.args())["status"], "ok")
        self.creates.limit = 1
        self.assertIn("daily_cap", self.writer.answer("example", "file", self.args(key="d" * 32, title="Another"))["why"], "the business's allowance is spent")
        self.assertEqual(len(self.writer.files.filed["example"]), 1, "and what was not made takes no place of the seat's")

    def test_never_a_ready_label_or_a_system_namespace(self):
        self.assertEqual(self.writer.answer("example", "file", self.args(labels=["ghost-ready"]))["status"], "refused")
        self.assertEqual(self.writer.answer("example", "file", self.args(labels=["from:x y"]))["status"], "refused")
        self.assertEqual(self.plane.created, [])


class FileLimits(Case):
    """No title twice; an hour's and a day's limit only where the lab sets one, and what that stops is kept (2026-12-21: 20 a day refused real tickets)."""

    def setUp(self):
        super().setUp()
        self.now, self.count = 1_800_000_000.0, 0
        self.creates.limit = None
        self.writer.files = SW.SeatFiles(per_hour=3, per_day=5, clock=lambda: self.now)

    def file(self, title=None, project="ACME", key=None):
        self.count += 1
        self.plane.create_answer = {"result": "created", "ref": f"{project}-{self.count}", "url": None}
        return self.writer.answer("example", "file", {"key": key or f"{self.count:032x}", "title": title or f"Ticket {self.count}", "text": "Why: x.",
                                                      "labels": [], "tracker": "plane", "project": project})

    def test_no_count_by_default_and_a_loop_of_one_item_still_stops(self):
        self.writer.files = SW.SeatFiles(*SW.parse_file_limits("", ""), clock=lambda: self.now)
        self.assertEqual({self.file()["status"] for _ in range(300)}, {"ok"})
        again = [self.file("The same thing broke")["why"] if n else self.file("The same thing broke")["status"] for n in range(3)]
        self.assertEqual((again[0], [w.split(":")[0] for w in again[1:]]), ("ok", ["duplicate"] * 2))

    def test_one_over_the_guard_is_kept_and_filed_by_itself(self):
        self.writer.files, self.writer.clock = SW.SeatFiles(per_hour=2, clock=lambda: self.now), lambda: self.now
        self.writer.held.save = lambda: True
        for _ in range(2):
            self.file()
        why = self.file("Third", key="c" * 32)["why"]
        self.assertTrue(why.startswith("hourly_cap: 2 new items an hour") and why.endswith("KEPT with its text: it is filed by itself when there is room, do not send it again"), why)
        self.assertLessEqual(len(why), 200)
        self.assertIn(". KEPT", self.file("Third", key="d" * 32)["why"], "the same words under another key")
        self.assertIn("KEPT", self.file("Fourth", key="e" * 32)["why"])
        self.assertEqual(self.writer.held.count("example"), 2, "sent again under another key: once")
        # A restart keeps them, words and all.
        held = SW.SeatHeld(save=lambda: True)
        self.assertEqual(held.restore(json.loads(json.dumps(self.writer.held.snapshot(self.now))), self.now), 2)
        self.writer.held = held
        self.assertEqual(self.writer.release("example"), 0, "no room yet")
        self.now += 3601
        self.plane.create_answer = {"result": "failed", "why": "timeout"}
        self.assertEqual((self.writer.release("example"), held.count("example")), (0, 2), "the tracker did not take it: it stays")
        self.now += SW.HELD_RETRY_SECONDS
        self.plane.create_answer = {"result": "created", "ref": "ACME-50", "url": None}
        self.assertEqual((self.writer.release("example"), held.count("example")), (2, 0))
        self.assertEqual({items[0]["title"] for items, allowed in self.plane.created[-2:] if allowed}, {"Third", "Fourth"})
        self.assertIn("Why: x.", self.plane.created[-1][0][0]["text"])

    def over(self):
        """The writer with its hour used up and one kept item, `c…`, whose hour is over."""
        self.writer.files, self.writer.clock = SW.SeatFiles(per_hour=1, clock=lambda: self.now), lambda: self.now
        self.writer.held.save = lambda: True
        self.file()
        self.assertIn(". KEPT", self.file("Third", key="c" * 32)["why"])

    def test_what_an_earlier_count_kept_is_filed_once_there_is_none(self):
        self.over()
        self.writer.files = SW.SeatFiles(clock=lambda: self.now)
        self.assertEqual((self.writer.release("example"), self.writer.held.count("example")), (1, 0))

    def test_kept_is_said_only_once_it_is_on_disk(self):
        import state
        self.over()
        self.writer.held = SW.SeatHeld(save=lambda: False)
        self.assertIn("NOT KEPT", self.file("Fourth")["why"])
        self.assertEqual(self.writer.held.count("example"), 0)
        with tempfile.TemporaryDirectory() as directory:
            held = SW.SeatHeld()
            kept = state.StateFile(directory, {"seat_held": held})
            held.save, self.writer.held = kept.save, held
            self.assertIn(". KEPT", self.file("Fourth", key="e" * 32)["why"])
            again = SW.SeatHeld()
            state.StateFile(directory, {"seat_held": again}).load()
            self.assertEqual(again.first("example")["title"], "Fourth", "a broker killed right after its answer still has it")

    def test_other_words_under_a_kept_title_are_never_dropped_in_silence(self):
        self.over()
        other = {"key": "d" * 32, "title": "third.", "text": "Something else.", "labels": [], "tracker": "plane", "project": "ACME"}
        self.assertTrue(self.writer.answer("example", "file", other)["why"].startswith("duplicate: a kept ticket has this title"))
        self.now += 3601
        self.assertTrue(self.writer.answer("example", "file", other)["why"].startswith("duplicate:"), "nor does it take the kept one's place")
        self.assertEqual(self.writer.held.count("example"), 1)
        mine = dict(self.writer.held.first("example"))
        for change in ({"labels": ["repo:app"]}, {"tracker": "linear"}, {"text": "Other."}, {"title": "Another"}):
            self.assertIn("refused", self.writer.answer("example", "file", {**mine, **change})["status"], change)
        self.assertIn(". KEPT", self.writer.answer("example", "file", mine)["why"], "the very same one: told again")
        self.assertEqual(self.writer.release("example"), 1)
        self.assertTrue(self.plane.created[-1][0][0]["text"].startswith(mine["text"]), "what was kept is what is filed")

    def test_a_failed_write_never_says_kept(self):
        import state
        with tempfile.TemporaryDirectory() as directory:
            held = SW.SeatHeld()
            kept = state.StateFile(directory, {"seat_held": held})
            held.save = kept.save
            args = {"key": "c" * 32, "title": "A", "text": "x", "labels": None, "tracker": "plane", "project": "ACME"}
            self.assertEqual(held.keep("other", dict(args)), "kept")
            with mock.patch("os.replace", side_effect=OSError):
                self.assertEqual(held.keep("example", dict(args)), "no", "the same key is on disk, for another company")
            self.assertEqual(held.count("example"), 0)

    def test_one_made_whose_answer_was_lost_is_filed_once(self):
        self.over()
        self.now += 3601
        board, lost = {}, [True]

        def create(business, items, allowance):         # a tracker that finds an item by its key, and whose first answer is lost
            there = items[0]["key"] in board
            board.setdefault(items[0]["key"], items[0]["title"])
            return [{"key": items[0]["key"], "result": "failed", "why": "timeout"} if lost and lost.pop()
                    else {"key": items[0]["key"], "result": "present" if there else "created", "ref": "ACME-50", "url": None}]
        self.plane.create = create
        self.assertEqual((self.writer.release("example"), self.writer.held.count("example")), (0, 1))
        self.now += SW.HELD_RETRY_SECONDS
        self.assertEqual((self.writer.release("example"), self.writer.held.count("example")), (1, 0))
        self.assertEqual(board, {"seat/" + "c" * 32: "Third"}, "one item")

    def test_a_kept_one_that_cannot_be_filed_stays_and_holds_up_nobody(self):
        self.over()
        self.now += 3601
        whole = self.plane.create
        self.plane.create = lambda *a: (_ for _ in ()).throw(http.client.IncompleteRead(b""))
        self.assertEqual((self.writer.release("example"), self.writer.held.count("example")), (0, 1))
        self.assertEqual(self.writer.release("example"), 0, "not again before its minute")
        self.plane.create = whole

    def ends(self, tries, **answer):
        """The kept item tried so often, a retry apart; how many still wait."""
        for _ in range(tries):
            self.writer.release("example")
            self.now += SW.HELD_AGAIN_SECONDS
        return self.writer.held.count("example")

    def test_a_kept_one_that_exists_meanwhile_ends_on_that_ticket(self):
        self.over()
        self.writer.held.held["example"][0]["text"] = "Why: x." + "y" * 7000
        self.now += 3601
        self.writer.files.per_hour = 9
        place, _new, _why = self.writer.files.take("example", "f" * 32, "ACME", "third")
        self.writer.files.created(place, "ACME-77")
        self.plane.update_answer = {"result": "failed", "why": "get_comments"}
        self.assertEqual(self.ends(1), 1, "its text is nowhere yet: it waits")
        self.plane.update_answer, whole = {"result": "posted", "why": "ok"}, self.plane.updates
        for part in (lambda *a: [], lambda *a: whole(*a)[:1]):
            self.plane.updates = part
            self.assertEqual(self.ends(1), 1, "not all of its text is there")
        self.plane.updates = whole
        self.writer.files.created(place, "ACME-77")
        made = len(self.plane.created)
        self.assertEqual((self.ends(1), len(self.plane.created)), (0, made), "no second one")
        said = self.plane.updated[-2:]
        self.assertEqual([(u["item"], u["project"], u["key"]) for u in said], [("ref:ACME-77", "ACME", "seat/" + "c" * 32 + more) for more in ("", "/3900")])
        self.assertTrue("".join(u["text"] for u in said).endswith("Why: x." + "y" * 7000), "all of it")
        # VECTOR is told once, with its next answer, and a restart keeps the word.
        held = SW.SeatHeld(save=lambda: True)
        held.restore(json.loads(json.dumps(self.writer.held.snapshot(self.now))), self.now)
        self.writer.held = held
        self.assertEqual(held.notes("example"), ['"Third" is not a ticket of its own: ACME-77 covers it, and has its text'])
        held.told("example", 1)
        self.assertEqual(held.notes("example"), [])

    def test_one_its_project_will_never_take_is_filed_where_it_can_be(self):
        self.over()
        self.now += 3601
        self.writer.files.per_hour = 9
        mine = self.writer.held.first("example")
        self.writer.held.held["example"] = [{**mine, "project": "GONE", "labels": ["repo:app"]}]
        self.plane.create = lambda business, items, allowance, whole=self.plane.create: (
            [{"key": items[0]["key"], "result": "failed", "why": "unknown_project"}] if items[0]["project"] == "GONE" else whole(business, items, allowance))
        self.assertEqual(self.ends(SW.HELD_TRIES), 1)
        lost = self.plane.create_answer
        self.plane.create_answer = {"result": "failed", "why": "timeout"}
        self.assertEqual(self.ends(1), 1, "made, for all we know, and the answer was lost")
        self.plane.create_answer = lost
        self.assertEqual(self.ends(1), 0)
        self.assertEqual({(items[0]["key"], items[0]["project"]) for items, _allowed in self.plane.created[-2:]}, {("seat/" + "c" * 32, "ACME")}, "both times")
        last = self.plane.created[-1][0][0]
        self.assertEqual((last["project"], last["title"]), ("ACME", "Third"))
        self.assertIn("Asked for in GONE, with the labels repo:app. The tracker did not take it there (unknown_project).", last["text"])
        self.assertNotIn("repo:app", last["labels"])
        self.assertEqual(len(self.writer.held.notes("example")), 1)

    def test_a_label_its_own_project_refuses_is_left_out(self):
        self.over()
        self.now += 3601
        self.writer.files.per_hour = 9
        self.writer.held.held["example"][0]["labels"] = ["agent-ready"]
        self.assertEqual(self.ends(SW.HELD_TRIES + 1), 0)
        last = self.plane.created[-1][0][0]
        self.assertEqual((last["project"], last["title"], "agent-ready" in last["labels"]), ("ACME", "Third", False))

    def test_a_slow_tracker_does_not_keep_one_pass_going(self):
        self.over()
        self.now += 3601
        self.writer.files.per_hour = 99
        mine = self.writer.held.first("example")
        self.writer.held.held["example"] = [{**mine, "key": f"{n:032x}", "title": f"Kept {n}"} for n in range(15)]
        calls = []

        def slow(business, items, allowance):
            calls.append(items[0]["key"])
            self.now += SW.HELD_AGAIN_SECONDS + 1
            return [{"key": items[0]["key"], "result": "failed", "why": "timeout"}]
        self.plane.create = slow
        self.assertEqual(self.writer.release("example"), 0)
        self.assertEqual(len(calls), 1, "then the seat's own writes")
        self.plane.create = lambda business, items, allowance: calls.append(items[0]["key"]) or [{"key": items[0]["key"], "result": "failed", "why": "timeout"}]
        calls.clear()
        self.writer.release("example")
        self.assertEqual((len(calls), len(set(calls))), (SW.HELD_PASS, SW.HELD_PASS), "each once")

    def test_in_linear_one_that_exists_meanwhile_names_it_in_its_title(self):
        self.over()
        self.now += 3601
        self.writer.files.per_hour = 9
        self.writer.held.held["example"][0].update(tracker="linear", project="ENG")
        place, _new, _why = self.writer.files.take("example", "f" * 32, "ENG", "third", anywhere=True)
        self.writer.files.created(place, "ENG-7")
        self.linear.create_answer = {"result": "created", "ref": "ENG-8", "url": None}
        self.assertEqual(self.ends(2), 0)
        self.assertEqual([items[0]["title"] for items, _allowed in self.linear.created], ["Third (beside ENG-7)"])
        self.assertIn("ENG-8", self.writer.held.notes("example")[0])

    def test_a_tracker_that_is_away_ends_nothing(self):
        self.over()
        self.now += 3601
        self.plane.create_answer = {"result": "failed", "why": "timeout"}
        self.assertEqual(self.ends(SW.HELD_TRIES + 3), 1)
        self.assertEqual(self.writer.held.notes("example"), [])

    def test_a_loop_fills_no_disk_and_a_limit_of_none_at_all_keeps_nothing(self):
        self.writer.files = SW.SeatFiles(per_hour=1, clock=lambda: self.now)
        self.writer.held.save = lambda: True
        self.file()
        with mock.patch.object(SW, "MAX_HELD_BYTES", 400):
            answers = [self.file()["why"] for _ in range(5)]
        self.assertIn("KEPT with its text", answers[0])
        self.assertIn("NOT KEPT", answers[-1])
        self.assertLessEqual(max(map(len, answers)), 200)
        self.writer.files.per_hour, before = 0, self.writer.held.count("example")
        self.assertNotIn("KEPT", self.file()["why"])
        self.assertEqual(self.writer.held.count("example"), before)
        for bad in ([], {"example": [{"key": "x"}]}):
            with self.assertRaises(ValueError):
                SW.SeatHeld().restore(bad, self.now)

    def test_a_limit_the_lab_sets_holds_within_the_hour_and_again_at_the_days(self):
        self.assertEqual([self.file()["status"] for _ in range(4)], ["ok", "ok", "ok", "refused"])
        self.now += 20 * 60
        self.assertIn("hourly_cap: 3 new items an hour from the seat for this company; the next fits in 41 minutes. NOT KEPT", self.file()["why"])
        self.now += 41 * 60
        self.assertEqual([self.file()["status"] for _ in range(2)], ["ok", "ok"])
        self.now += 3601
        self.assertTrue(self.file()["why"].startswith("daily_cap: 5 new items a day"))
        self.assertEqual(len(self.plane.created), 5, "a refused one never reaches the tracker")
        self.now += 24 * 3600
        self.assertEqual(self.file()["status"], "ok")

    def test_a_title_filed_again_names_the_item_that_has_it(self):
        self.assertEqual(self.file("Fix the parser")["status"], "ok")
        self.now += 12 * 60
        answer = self.file("  fix the  Parser. ")
        self.assertEqual(answer["status"], "refused")
        self.assertTrue(answer["why"].startswith("duplicate: ACME-1 has this title, filed from the seat 12 minutes ago."), answer["why"])
        self.assertLessEqual(len(answer["why"]), 200, "the store takes no longer one")
        self.assertEqual(self.file("Fix the parser", project="OTHER")["status"], "ok", "another project's is another item")
        self.assertEqual(self.file("Fix the parser on empty input")["status"], "ok")
        self.now += 24 * 3600
        self.assertEqual(self.file("Fix the parser")["status"], "ok")

    def test_the_same_key_again_is_the_same_write_even_at_the_limit(self):
        for _ in range(3):
            self.file()
        self.plane.create_answer = {"result": "present", "ref": "ACME-3", "url": None}
        answer = self.writer.answer("example", "file", {"key": f"{3:032x}", "title": "Ticket 3", "text": "Why: x.", "labels": [], "tracker": "plane", "project": "ACME"})
        self.assertEqual(answer["data"]["result"], "present")
        self.assertEqual(len(self.writer.files.filed["example"]), 3)

    def answered(self, key="a" * 32, project="ACME", title="Fix the parser", **result):
        """One write with this key, the tracker answering so."""
        self.plane.create_answer = {"ref": None, "url": None, **result}
        return self.writer.answer("example", "file", {"key": key, "title": title, "text": "Why: x.", "labels": [], "tracker": "plane", "project": project})

    def test_one_the_tracker_surely_did_not_make_takes_no_place(self):
        for why in ("create_400", "unknown_project", "get_projects", "not_a_list"):
            self.assertEqual(self.answered(result="failed", why=why)["status"], "failed")
            self.assertEqual(self.writer.files.filed["example"], [], why)
        self.plane.create = lambda *a: (_ for _ in ()).throw(TrackerError("no_token"))
        self.assertEqual(self.answered(result="created")["status"], "failed")
        self.assertEqual(self.writer.files.filed["example"], [], "raised before anything was sent")

    def test_one_with_no_answer_keeps_its_place_and_its_retry_settles_it(self):
        self.assertEqual(self.answered(result="failed", why="timeout")["status"], "failed")
        self.assertEqual(len(self.writer.files.filed["example"]), 1, "it may be there")
        self.assertEqual(self.answered(result="present", ref="ACME-9")["data"]["result"], "present")
        self.assertEqual([f[3] for f in self.writer.files.filed["example"]], ["ACME-9"])
        self.assertIn("duplicate: ACME-9", self.answered(key="b" * 32, result="created")["why"])

    def test_one_with_no_answer_does_not_block_another_try_with_a_new_key(self):
        self.answered(result="failed", why="create_503")
        self.assertEqual(self.answered(key="b" * 32, result="created", ref="ACME-9")["status"], "ok", "it may not be there: the ticket is not lost")

    def test_a_retry_makes_an_item_only_when_a_new_one_would_be_allowed(self):
        self.answered(key="a" * 32, title="First", result="failed", why="timeout")
        self.now += 3601
        for n in range(3):
            self.assertEqual(self.answered(key=f"{n:032x}", title=f"Other {n}", result="created")["status"], "ok")
        self.assertIn("hourly_cap", self.answered(key="a" * 32, title="First", result="created")["why"])
        self.assertEqual(self.plane.created[-1][1], 0, "asked whether it is there, never told to make it")
        self.now += 3601
        self.assertEqual(self.answered(key="a" * 32, title="First", result="created")["status"], "ok")
        self.assertEqual(max(f[0] for f in self.writer.files.filed["example"]), self.now, "and it counts from when it was made")

    def test_a_retry_changes_nothing_until_the_tracker_answers(self):
        self.answered(title="First", result="failed", why="timeout")
        asked = self.now
        self.now += 1800
        self.assertEqual(self.answered(title="Reworded", result="present", ref="ACME-9")["status"], "ok")
        self.assertEqual(self.plane.created[-1][1], 0, "with another title it is only looked for")
        self.assertEqual(self.writer.files.filed["example"][0][0], asked, "it counts from when it was made, not from the retry")
        self.assertIn("duplicate: ACME-9", self.answered(key="b" * 32, title="First", result="created")["why"], "the item has the first try's title")
        self.assertEqual(self.answered(key="c" * 32, title="Reworded", result="created", ref="ACME-10")["status"], "ok")

    def test_a_reworded_retry_never_makes_the_item(self):
        self.answered(title="First", result="failed", why="timeout")
        self.assertIn("reworded:", self.answered(title="Reworded", result="refused", why="daily_cap")["why"])
        self.assertEqual(self.plane.created[-1][1], 0)
        self.assertEqual(self.answered(title="First", result="created", ref="ACME-9")["status"], "ok", "the first title still can")

    def test_an_unanswered_retry_that_could_make_it_counts_from_then(self):
        self.answered(result="failed", why="timeout")
        self.now += 1800
        self.answered(result="failed", why="timeout")
        self.answered(result="present", ref="ACME-9")
        self.assertEqual([(f[0], f[3]) for f in self.writer.files.filed["example"]], [(self.now, "ACME-9")])

    def test_a_retry_the_tracker_surely_refused_keeps_the_first_trys_time(self):
        self.answered(result="failed", why="timeout")
        asked = self.now
        self.now += 1800
        for why in ("create_400", "unknown_project", "unknown_team"):
            self.assertEqual(self.answered(result="failed", why=why)["status"], "failed")
            self.assertEqual([(f[0], f[3]) for f in self.writer.files.filed["example"]], [(asked, "")], why)

    def test_one_the_tracker_has_but_could_not_be_read_keeps_the_first_trys_time(self):
        self.answered(result="failed", why="timeout")
        asked = self.now
        self.now += 1800
        self.answered(result="failed", why="lookup_404")
        self.assertEqual([(f[0], f[3]) for f in self.writer.files.filed["example"]], [(asked, "")])
        self.answered(key="b" * 32, title="Other", result="failed", why="lookup_502")
        self.assertEqual(len(self.writer.files.filed["example"]), 2, "it is there")

    def test_one_whose_answer_broke_off_keeps_its_place(self):
        self.plane.create = lambda *a: (_ for _ in ()).throw(http.client.IncompleteRead(b""))
        with self.assertRaises(http.client.IncompleteRead):
            self.answered(result="created")
        self.assertEqual([f[3] for f in self.writer.files.filed["example"]], [""], "it may be there")

    def test_a_key_is_one_item_for_all_of_linear_and_one_for_each_plane_project(self):
        for anywhere, places in ((True, 1), (False, 2)):
            files = SW.SeatFiles(clock=lambda: self.now)
            place, new, _why = files.take("example", "a" * 32, "ACME", "One", anywhere)
            files.created(place, "ACME-9")
            other, new, why = files.take("example", "a" * 32, "DOCS", "Two", anywhere)
            self.assertEqual((len(files.filed["example"]), new), (places, not anywhere))
            if anywhere:
                self.assertIs(other, place)
                self.assertIn("gone: this key's item (ACME-9)", why)

    def test_with_both_limits_used_up_the_longer_wait_is_said(self):
        self.writer.files = SW.SeatFiles(1, 1, clock=lambda: self.now)
        self.answered(result="created")
        self.assertIn("daily_cap: 1 new items a day from the seat for this company; the next fits in 1441 minutes. NOT KEPT",
                      self.answered(key="b" * 32, title="Other", result="created")["why"])

    def test_asking_whether_it_is_there_names_no_label_to_make(self):
        write = {"key": "a" * 32, "title": "First", "text": "Why: x.", "labels": ["repo:web"], "tracker": "plane", "project": "ACME"}
        self.plane.create_answer = {"result": "failed", "why": "timeout", "ref": None, "url": None}
        self.writer.answer("example", "file", write)
        self.assertEqual(self.plane.created[-1][0][0]["labels"], ["agent-filed", "repo:web", "kind:task"])
        self.writer.files.per_hour = 0
        self.writer.answer("example", "file", write)
        self.assertEqual((self.plane.created[-1][0][0]["labels"], self.plane.created[-1][1]), ([], 0))

    def test_one_that_could_not_be_looked_for_is_never_said_to_be_gone(self):
        self.answered(result="created", ref="ACME-9")
        self.assertEqual(self.answered(result="failed", why="ask_503"), {"status": "failed", "why": "ask_503"})
        self.assertEqual([f[3] for f in self.writer.files.filed["example"]], ["ACME-9"])

    def test_a_retry_the_business_has_no_room_for_keeps_its_old_time(self):
        self.answered(result="failed", why="timeout")
        asked, self.creates.limit = self.now, 0
        self.now += 1800
        self.assertIn("daily_cap: the business's", self.answered(result="created")["why"])
        self.assertEqual([(f[0], f[3]) for f in self.writer.files.filed["example"]], [(asked, "")])

    def test_a_new_one_the_business_has_no_room_for_takes_no_place_whatever_fails(self):
        self.creates.limit = 0
        self.plane.create = lambda business, items, allowance: [{"key": items[0]["key"], "result": "failed", "why": "timeout"}]
        self.assertEqual(self.answered(result="created")["status"], "failed")
        self.assertEqual(self.writer.files.filed["example"], [], "nothing was allowed, so nothing was made")

    def test_a_retry_is_no_second_item_of_a_title_another_key_filed_since(self):
        self.answered(key="a" * 32, result="failed", why="timeout")
        self.answered(key="b" * 32, result="created", ref="ACME-9")
        self.assertIn("duplicate: ACME-9", self.answered(key="a" * 32, result="created")["why"])
        self.assertEqual(self.plane.created[-1][1], 0)

    def test_a_key_whose_item_was_deleted_makes_no_second(self):
        self.answered(result="created", ref="ACME-9")
        self.assertIn("gone: this key's item (ACME-9)", self.answered(result="created")["why"])

    def test_one_made_without_a_ref_is_still_found_again(self):
        self.assertEqual(self.answered(result="created")["status"], "ok")
        self.assertIn("duplicate: an item has this title", self.answered(key="b" * 32, result="created")["why"])

    def test_a_key_used_in_another_project_is_another_item_and_counts(self):
        for project in ("ACME", "OTHER", "THIRD"):
            self.assertEqual(self.answered(project=project, result="created")["status"], "ok")
        self.assertIn("hourly_cap", self.answered(project="FOURTH", result="created")["why"])

    def test_each_company_has_its_own(self):
        for _ in range(3):
            self.file()
        self.assertTrue(self.writer.files.take("other", KEY, "ACME", "Ticket 1")[1])

    def test_a_restart_gives_nothing_back_and_keeps_no_words(self):
        self.file("A private title")
        self.file()
        kept = json.loads(json.dumps(self.writer.files.snapshot(self.now)))
        self.assertNotIn("private", json.dumps(kept).lower())
        self.assertNotIn(f"{1:032x}", json.dumps(kept))
        self.writer.files = SW.SeatFiles(per_hour=3, per_day=5, clock=lambda: self.now)
        self.assertEqual(self.writer.files.restore(kept, self.now), 2)
        self.assertIn("duplicate: ACME-1", self.file("A private title")["why"])
        self.assertEqual([self.file()["status"] for _ in range(2)], ["ok", "refused"])
        self.assertEqual(SW.SeatFiles().restore(kept, self.now + 25 * 3600), 0)
        for bad in ([], {"example": 1}, {"example": [[1, "x", "y", ""]]}, {"example": [[True, "a" * 32, "b" * 32, ""]]}, {"example": [[10 ** 400, "a" * 32, "b" * 32, ""]]},
                    {"example": [[float("nan"), "a" * 32, "b" * 32, ""]]}, {"example": [[1, "a" * 32, "b" * 32, "words here"]]}):
            with self.assertRaises(ValueError):
                SW.SeatFiles().restore(bad, self.now)

    def test_the_labs_settings(self):
        self.assertEqual(SW.parse_file_limits("", ""), (None, None), "no limit")
        self.assertEqual(SW.parse_file_limits(" 5 ", "0"), (5, 0))
        for bad in ("many", "-1", "2001", "1.5", "99999"):
            for pair in ((bad, ""), ("", bad)):
                with self.assertRaises(ValueError):
                    SW.parse_file_limits(*pair)
        self.writer.files = SW.SeatFiles(0, 0, clock=lambda: self.now)
        self.assertEqual(self.file()["why"], "hourly_cap: 0 new items an hour from the seat for this company")

    def test_the_log_names_what_refused_and_nothing_the_write_said(self):
        for why, rule in (("daily_cap: 200 new items a day", "daily_cap"), ("gone: this key's item (ACME-4) is no longer there", "gone"),
                          ("label: Secret plan starts or holds work", "label"), ("title, text and project: a new item's", "title"),
                          ("no item ACME-4 in the business's plane (moved or deleted?)", "no_item"), ("no label named Secret plan in ACME: found, never made", "no_label"),
                          ("the item is not of a shape the tracker client takes", "shape"), ("Secret plan: anything else", "refused"), ("", "refused")):
            self.assertEqual(SW.refused_by(why), rule)

    def test_the_log_names_the_limit_never_the_title(self):
        self.file("Hush plan")
        store = Store([{"id": WRITE_ID, "op": "file", "args": {"key": "f" * 32, "title": "Hush plan", "text": "x", "labels": [], "tracker": "plane", "project": "ACME"}}])
        writer = self.make(store)
        writer.files = self.writer.files
        writer.once("example", wait=0)
        self.assertEqual(set(store.sent[-1][3]), {"status", "why"})
        self.assertEqual((self.lines[-1]["result"], self.lines[-1]["why"]), ("refused", "duplicate"))
        self.assertNotIn("Hush", json.dumps(self.lines))


class FromTheStore(Case):
    def test_how_a_kept_ticket_ended_goes_with_the_next_answer_once(self):
        asks = [{"id": WRITE_ID, "op": "label", "args": {"key": KEY, "ref": "ACME-8", "label": "docs", "reason": "x", "tracker": "plane", "project": "ACME", "item": ITEM}}]
        store = Store(asks)
        writer = self.make(store)
        writer.held.end("example", "c" * 32, "\"Third\" is not a ticket of its own: ACME-77 covers it, and has its text")
        for told in (True, False):
            writer.once("example", wait=0)
            answer = store.sent[-1][3]
            self.assertEqual("ended" in answer["data"], told)
            self.assertEqual(seattracker.check_result(answer), answer, "the store takes it")
            store.writes = list(asks)

    def test_taken_made_posted_and_recorded_without_a_word(self):
        store = Store([{"id": WRITE_ID, "op": "label", "args": {"key": KEY, "ref": "ACME-8", "label": "secret-plan", "reason": "Hush words.",
                                                              "tracker": "plane", "project": "ACME", "item": ITEM}}])
        self.assertEqual(self.make(store).once("example", wait=0), 1)
        (_get, (method, path, business, body)) = store.sent
        self.assertEqual((method, path, business, body["status"]), ("POST", f"/v1/seat/writes/{WRITE_ID}/result", "example", "ok"))
        (line,) = [f for f in self.lines if f["event"] == "seat_write"]
        self.assertEqual((line["by"], line["op"], line["tracker"], line["result"], line["outcome"]), ("coordinator", "label", "plane", "ok", "posted"))
        self.assertNotIn("secret-plan", json.dumps(self.lines))
        self.assertNotIn("Hush", json.dumps(self.lines))

    def test_at_shutdown_the_one_being_made_is_waited_for_and_no_other_is_begun(self):
        args = {"title": "One", "text": "x", "labels": [], "tracker": "plane", "project": "ACME"}
        store = Store([{"id": WRITE_ID, "op": "file", "args": {**args, "key": "e" * 32}},
                       {"id": "stw_" + "0b" * 12, "op": "file", "args": {**args, "title": "Two", "key": "f" * 32}}])
        writer, begun, go = self.make(store), threading.Event(), threading.Event()

        def create(business, items, allowance):
            begun.set()
            go.wait(5)
            return [{"key": items[0]["key"], "result": "created", "ref": "ACME-9", "url": None}]
        self.plane.create = create
        thread = threading.Thread(target=writer.once, args=("example", 0), daemon=True)
        thread.start()
        self.assertTrue(begun.wait(5))
        writer.stopping()
        self.assertFalse(writer.drain(0.01), "still being made")
        saved = []

        class State:
            def flush(self, _seconds):
                saved.append(writer.files.snapshot(writer.files.clock()))
        threading.Timer(0.05, go.set).start()
        broker.stop_serving([], State(), writers=[writer])
        thread.join(5)
        self.assertEqual([f[3] for f in saved[0]["example"]], ["ACME-9"], "the last state has it")
        self.assertEqual([path for _m, path, *_ in store.sent if path.endswith("/result")], [f"/v1/seat/writes/{WRITE_ID}/result"],
                         "the second is left for the next broker")

    def test_a_bad_write_id_is_passed_over_and_an_old_store_waits(self):
        store = Store([{"id": "srd_" + "0a" * 12, "op": "label", "args": {}}])
        self.assertEqual(self.make(store).once("example", wait=0), 0)
        self.assertEqual(len(store.sent), 1, "nothing posted")
        self.assertEqual(self.make(Store(status=404)).once("example", wait=0), -1)
        self.assertEqual(self.make(Store(status=500)).once("example", wait=0), -2)

    def test_a_business_without_that_tracker(self):
        self.assertEqual(self.writer.answer("other", "label", {"tracker": "plane", "key": KEY}), {"status": "failed", "why": "no_plane_for_business"})
        self.assertEqual(self.writer.answer("example", "close", {})["status"], "refused")


if __name__ == "__main__":
    unittest.main()
