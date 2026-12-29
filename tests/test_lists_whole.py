"""Lists that were cut at a fixed number with the rest dropped, without a word
(scripts/agentlib/whole.py): each goes whole now, in as many calls or blocks
as it needs, and what is bounded all the same is said, in the run's log and
by the shift doctor's `lists_cut`."""

import contextlib
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import fake_github as fx  # (puts scripts/ on the path)
import act
import lead_tick
import session_tick
from agentlib import doctor, feed, markers, schedules, sessions, systemwork, ticklinks, trackeritems, whole, workposts
from agentlib.github import ACTIONS_BOT

NOW = workposts.WHOLE_SINCE + timedelta(days=3)


def quiet(call, *args, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        return call(*args, **kwargs), out.getvalue()


class Roster:
    lead = "vector"

    def known(self, ghost):
        return ghost in ("fandroid", "koschei")

    def callsign(self, ghost):
        return str(ghost).upper()


class Helper(unittest.TestCase):
    def setUp(self):
        whole.cuts(clear=True)
        self.addCleanup(whole.cuts, clear=True)

    def test_batches_hold_everything_in_order_within_both_limits(self):
        items = list(range(250))
        self.assertEqual([len(b) for b in whole.batches(items, 120)], [120, 120, 10])
        self.assertEqual(whole.batches([], 120), [])
        words = ["x" * n for n in (40, 40, 200, 1)]
        parts = whole.batches(words, 100, 100)
        self.assertEqual(parts, [words[:2], [words[2]], [words[3]]], "one too large by itself stands alone")

    def test_a_cut_is_said_and_kept_once_at_its_worst(self):
        kept, said = quiet(whole.first, "the answers", list(range(9)), 4)
        self.assertEqual((kept, said), ([0, 1, 2, 3], "::warning::Cut the answers: 4 of 9.\n"))
        quiet(whole.first, "the answers", list(range(6)), 4)
        self.assertEqual(quiet(whole.first, "all of it", [1], 4), ([1], ""))
        self.assertEqual(whole.cuts(), [{"what": "the answers", "kept": 4, "of": 9}])


class TheTicksCalls(unittest.TestCase):
    def sent(self, answers=()):
        """(calls made, what stands in for send_batch); `answers`: {the nth call: its status}, 200 for the others."""
        calls = []

        def send(broker, route, body, failed, warnings, refused):
            calls.append((route, body))
            if len(calls) in answers:
                status = answers[len(calls)]
                warnings.append(f"{failed}: the account broker answered {status}")
                refused += [status] if status < 500 else []
                return {}
            return {"kept": len(body.get("posts") or body.get("links") or body.get("edges") or [])}
        return calls, mock.patch.object(session_tick, "send_batch", send)

    def test_every_post_goes_and_the_hand_offs_with_them(self):
        """820 of 826 batches held exactly the first 120, and hand-offs and messages are listed last."""
        at = markers.iso(NOW - timedelta(minutes=20))
        events = [{"type": "pr.merged", "session": {"anchor": f"github:42#{n}"}, "occurred_at": at, "source": {"key": str(n)},
                   "payload": {"repo": "app", "issue": n, "pr": 1000 + n}} for n in range(1, 131)]
        context = sessions.Context("example-co", "example-org", "agents", "https://github.com", {"app": 42}, titles={})
        writers = {f"github:42#{n}": "fandroid" for n in range(1, 131)}
        plan = {"ghost_messages": [], "kept_records": []}
        with mock.patch.object(workposts.Posts, "messages", lambda posts, lines: (posts.recent(at), posts.add(
                "last", "message", "app", 1, "@KOSCHEI (a hand-over) the parser is yours", "fandroid", to="koschei"))):
            posts = workposts.posts_of(context, events, plan, Roster(), writers, NOW)
        self.assertEqual(len(posts), 131)
        self.assertEqual(posts[-1]["kind"], "message")
        calls, stand_in = self.sent()
        with stand_in:
            self.assertEqual(session_tick.send_work_posts("https://broker.example", posts, []), {"kept": 131})
        self.assertEqual([len(body["posts"]) for _route, body in calls], [120, 11])

    def test_the_first_tick_that_sends_all_does_not_say_hours_of_old_ones(self):
        now = workposts.WHOLE_SINCE + timedelta(minutes=10)

        def merged(n, minutes):
            return {"type": "pr.merged", "session": {"anchor": f"github:42#{n}"}, "occurred_at": markers.iso(now - timedelta(minutes=minutes)),
                    "source": {"key": str(n)}, "payload": {"repo": "app", "issue": n, "pr": 1000 + n}}
        context = sessions.Context("example-co", "example-org", "agents", "https://github.com", {"app": 42}, titles={})
        events = [merged(n, 60) for n in range(1, 201)] + [merged(n, 5) for n in range(201, 206)]
        posts = workposts.posts_of(context, events, {}, Roster(), {f"github:42#{n}": "fandroid" for n in range(1, 206)}, now)
        self.assertEqual(len(posts), workposts.MAX_POSTS + 5)
        self.assertEqual({p["ticket"]["issue"] for p in posts[-5:]}, set(range(201, 206)))

    def test_links_go_in_as_many_calls_as_they_need(self):
        links = [{"from": f"pr:app#{n}", "to": "ticket:app#1", "kind": "implements"} for n in range(250)]
        calls, stand_in = self.sent()
        with stand_in:
            self.assertEqual(session_tick.send_links("https://broker.example", links, []), {"kept": 250})
        self.assertEqual([len(body["links"]) for _route, body in calls], [ticklinks.MAX_LINKS, ticklinks.MAX_LINKS, 50])
        self.assertEqual([l for _route, body in calls for l in body["links"]], links)

    def test_a_part_that_is_refused_holds_back_none_and_a_broker_that_is_down_is_asked_once(self):
        for status, made, more in ((502, 2, "; the rest waits for the next tick"), (400, 3, "")):
            calls, stand_in = self.sent(answers={2: status})
            warnings = []
            with stand_in:
                session_tick.send_links("https://broker.example", [{"from": str(n)} for n in range(250)], warnings)
            self.assertEqual(len(calls), made)
            self.assertEqual(warnings, [f"the links were not sent: the account broker answered {status} (part 2 of 3{more})"])

    def test_a_cards_edges_go_in_the_call_that_names_it(self):
        """The store takes off a complete card every edge its call does not name."""
        cards = [f"github:42#{n}" for n in range(900)]
        edges = [{"anchor": card, "kind": "waits_on", "to": {"kind": "ticket", "ref": f"app#{k}"}, "source": "issue"} for k in range(3) for card in cards]
        parts = workposts.edge_batches(cards, edges)
        self.assertEqual(sorted(a for complete, _ in parts for a in complete), sorted(cards))
        self.assertEqual(sum(len(given) for _, given in parts), len(edges))
        for complete, given in parts:
            self.assertTrue(len(complete) <= workposts.MAX_CARDS and len(given) <= workposts.MAX_EDGES)
            self.assertEqual({e["anchor"] for e in given}, set(complete), "each card's edges, whole, beside its name")
        self.assertEqual(workposts.edge_batches([], []), [])

    def test_a_card_with_more_edges_than_a_call_is_never_named_complete(self):
        edges = [{"anchor": "a", "kind": "waits_on", "to": {"kind": "ticket", "ref": f"app#{k}"}, "source": "issue"} for k in range(1500)]
        parts, said = quiet(workposts.edge_batches, ["a", "b"], edges)
        self.addCleanup(whole.cuts, clear=True)
        self.assertEqual((sum(len(e) for _, e in parts), [a for c, _ in parts for a in c]), (1500, ["b"]))
        self.assertIn("::warning::Cut a card's edges read whole", said)


def report(n):
    return {"identity": f"meeting/2026-12-20/L{n:04d}", "title": f"Report {n}", "text": "What was said.", "link": None}


class Reports(unittest.TestCase):
    def test_a_wrap_ups_reports_and_comments_are_all_written_and_read(self):
        wanted = [report(n) for n in range(1, 96)]
        blocks = systemwork.reports("x\n" + systemwork.report_block("call-wrapup", 5, wanted) + "\ny")
        self.assertEqual([r for _sid, _run, given in blocks for r in given], wanted)
        comments = [{"ref": f"ABC-{n}", "text": "Also said in the call.", "identity": f"meeting/2026-12-20/L{n:04d}"} for n in range(1, 26)]
        blocks = trackeritems.comment_requests(trackeritems.comment_block("call-wrapup", 5, comments))
        self.assertEqual([c for _sid, _run, given in blocks for c in given], comments)

    def test_the_tick_leaves_every_report_with_the_broker(self):
        calls = []

        def call(broker, method, route, identity, body=b"", **_more):
            calls.append(json.loads(body)["reports"])
            return 200, {}
        cfg = SimpleNamespace(system_work=SimpleNamespace(home=False))
        with mock.patch.object(lead_tick, "_call", call), mock.patch.object(lead_tick, "_identity", lambda broker: "t"):
            said = lead_tick.system_report(cfg, "https://broker.example", {"system_reports": [report(n) for n in range(1, 96)]})
        self.assertEqual([len(c) for c in calls], [40, 40, 15])
        self.assertIn("95 report(s)", said)


class Waits(unittest.TestCase):
    def line(self, count, moves=()):
        waiting = [{"repo": "app", "number": n, "kind": "queued", "rule": "work_step"} for n in range(1, count + 1)]
        return quiet(markers.waits_comment, 5, datetime(2026, 12, 24, tzinfo=timezone.utc), waiting, list(moves))

    def read(self, text):
        (entry,) = markers.waits_entries([{"user": {"login": ACTIONS_BOT}, "body": text}], ACTIONS_BOT)
        return entry

    def test_every_wait_and_every_move_is_on_the_line(self):
        moves = [{"repo": "app", "number": n, "by": "tick", "from": "queued"} for n in range(400)]
        text, said = self.line(700, moves)
        self.assertEqual(said, "")
        self.assertIn(" count=700 -->", text)
        entry = self.read(text)
        self.assertEqual((entry["kinds"], len(entry["rows"]), len(entry["moves"])), ({"queued": 700}, 700, 400))

    def test_more_than_a_comment_holds_keeps_the_true_count_and_the_moves_and_says_so(self):
        text, _said = self.line(5000, [{"repo": "app", "number": 1, "by": "person", "from": "queued"}])
        self.assertLessEqual(len(text), 65_000)
        self.assertIn(" count=5000 -->", text)
        self.assertEqual(len(self.read(text)["moves"]), 1)
        self.assertEqual(markers.waits_size(text), (len(self.read(text)["rows"]) + 1, 5000))

    def test_act_says_what_the_line_could_not_hold(self):
        self.addCleanup(whole.cuts, clear=True)
        step = SimpleNamespace(control=None, cfg=None)
        for waits, words in ((700, ""), (5000, r"::warning::Cut the Waits line: \d+ of 5000\.\n")):
            waiting = [{"repo": "app", "number": n, "kind": "queued", "rule": "work_step"} for n in range(1, waits + 1)]
            with mock.patch.object(act.runtime, "ledger_comments", lambda *a, **k: []), mock.patch.object(act.runtime, "run_id", lambda: 5), \
                    mock.patch.object(act.runtime, "now", lambda: NOW), mock.patch.object(act.ledgerwrite, "append") as append:
                _none, said = quiet(act.Actor.waits_line, step, waiting)
            self.assertRegex(said, f"^{words}$")
            self.assertIn(f" count={waits} -->", append.call_args.args[3])


class TheDoctorHears(unittest.TestCase):
    def test_what_plan_cut_and_what_the_feed_cut_are_one_ticket(self):
        whole.cuts(clear=True)
        self.addCleanup(whole.cuts, clear=True)
        self.assertEqual(feed.lists_cut({}), [])
        quiet(whole.first, "the feed's answers", [1, 2, 3], 2)
        found = feed.lists_cut({"cuts": [{"what": "comments", "kept": 200, "of": 230}, {"what": 4}, "odd"]})
        self.assertEqual(found, [{"what": "comments", "kept": 200, "of": 230}, {"what": "the feed's answers", "kept": 2, "of": 3}])
        (one,) = doctor.check_lists_cut({"control_repo": "agents", "schedule_filing": {"cuts": found}})
        self.assertEqual((one.severity, one.lane, one.repo, one.facts), ("slow", "coordinator", "agents", {"lists": ["comments", "the feed's answers"]}))
        self.assertIn("comments: 200 of 230", one.ticket_body)
        for nothing in ({}, {"schedule_filing": {"cuts": []}}, {"schedule_filing": {"cuts": None}}):
            self.assertEqual(doctor.check_lists_cut(nothing), [])

    def test_it_is_on_every_list(self):
        self.assertIn(("lists_cut", doctor.check_lists_cut), doctor.CHECKS)
        self.assertIn("lists_cut", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("lists_cut", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
