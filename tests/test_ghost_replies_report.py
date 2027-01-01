"""Seven days of messages between sessions, by channel, before anyone changes
how they are delivered (ticket 7873; agentlib/ghostreplies.py,
scripts/ghost_replies_report.py).

The fixture (tests/fixtures/ghost_replies/) is held to what the real store and
the real tick write: every event's payload has only keys the store's own
schema allows for its type (sessions/sessions.py PAYLOADS), message ids and
states as migrations 003 and 018 allow, keys as `send_message`, `_move`,
`ghost_reply` and `_expire_messages` write them; the ledger's lines are made by
the tick's own writer (ghostmessages.comment) and read by the planner's
reader (ghostmessages.lines). It holds retries (an event read twice, the
sender's own copy of a message, a ledger key written twice) and is stored
newest first, so replies and states are read before the messages they
belong to. No network."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
import random
import re
import sys
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

import ghost_replies_report
from agentlib import ghostmessages, ghostreplies

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "ghost_replies")
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
BOT = "github-actions[bot]"
GHOSTS = "ghost: fleet_task -> fleet_task"
# The words the fixture's ledger lines carry, as real lines do: never in the report.
WORDS = "Fixture words that must never reach the report."

_spec = importlib.util.spec_from_file_location("store_for_ghost_replies", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_ghost_replies"] = store
_spec.loader.exec_module(store)

# sessions/migrations/003_messages.sql and 018_notes_state.sql.
MESSAGE_ID = re.compile(r"^msg_[0-9a-hjkmnp-tv-z]{26}$")
STATES = {"queued", "delivered", "read", "answered", "acknowledged", "held", "expired", "stale_pane", "refused", "declined", "withdrawn"}
KINDS = {"note", "ask", "steer"}


def _load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return json.load(handle)


def made(events=None, ledger=None):
    return ghostreplies.report(_load("events.json") if events is None else events, _load("ledger.json") if ledger is None else ledger, BOT, NOW)


def sent(n, at, frm="ses_" + "a" * 26, to="ses_" + "b" * 26, kind="note", reply_to=None):
    mid = f"msg_{n:02d}" + "z" * 24
    return {"event_id": f"evt_s{n}", "tenant_seq": n * 10, "type": "message.sent", "occurred_at": at, "actor": {"kind": "ghost", "id": "builder"},
            "source": {"adapter": "store", "key": f"message/{mid}"},
            "payload": {"message_id": mid, "number": n, "kind": kind, "from_session": frm, "from_actor": {"kind": "ghost", "id": "builder"},
                        "to_session": to, "hop": 2 if reply_to else 1, "thread_root": reply_to or mid, "reply_to": reply_to, "refs": [],
                        "expires_at": "2027-01-05T00:00:00Z", "state": "queued", "reason": None, "bound_generation": None,
                        "from_ghost": "builder", "from_kind": "fleet_task", "to_short": "GS-2", "to_ghost": "tester", "to_kind": "fleet_task"}}


def state(n, at, st, seq):
    mid = f"msg_{n:02d}" + "z" * 24
    return {"event_id": f"evt_t{n}_{st}", "tenant_seq": seq, "type": "message.state", "occurred_at": at, "actor": {"kind": "system", "id": "store"},
            "source": {"adapter": "store", "key": f"message/{mid}/{st}"}, "payload": {"message_id": mid, "state": st, "reason": None, "by": "ghost"}}


class FixtureIsTheReal(unittest.TestCase):
    def test_events_have_only_what_the_store_writes(self):
        for event in _load("events.json"):
            allowed = store.PAYLOADS[event["type"]]
            self.assertLessEqual(set(event["payload"]), set(allowed), event["source"]["key"])
            # The store's own check on every appended event (sessions/sessions.py `_payload`): keys, types and lengths.
            store._payload(event["type"], event["payload"])
            self.assertRegex(event["payload"]["message_id"], MESSAGE_ID)
            if event["type"] == "message.sent":
                self.assertIn(event["payload"]["kind"], KINDS)
                self.assertNotIn("text", event["payload"])  # the words stay on the message (class sensitive), never in an event
            else:
                self.assertIn(event["payload"]["state"], STATES)

    def test_the_store_refuses_what_the_fixture_must_not_hold(self):
        good = _load("events.json")[0]
        for event in (sent(1, "2026-12-29T10:00:00Z"), state(1, "2026-12-29T10:01:00Z", "read", 11)):
            store._payload(event["type"], event["payload"])  # the tests' own events pass the store's check too
        sent_one = next(e for e in _load("events.json") if e["type"] == "message.sent")
        for kind, payload in (("message.sent", {**sent_one["payload"], "text": WORDS}),  # a body never rides on an event
                              ("message.sent", {**sent_one["payload"], "number": "seven"}),
                              ("message.state", {**good["payload"], "state": "x" * 21})):
            with self.assertRaises(store.Invalid):
                store._payload(kind, payload)

    def test_ledger_comments_have_what_github_returns(self):
        # Each ledger entry is an issue comment as GitHub's REST API lists it: the fields its schema requires, recorded in
        # tests/fixtures/github_openapi_issue_comments.json (@octokit/openapi 24.0.0, API version 2022-11-28, read 2026-12-23).
        with open(os.path.join(ROOT, "tests", "fixtures", "github_openapi_issue_comments.json"), encoding="utf-8") as handle:
            schema = json.load(handle)
        required = schema["list_repository_comments"]["comment_required"]
        self.assertIn("updated_at", required)  # what the reader's edit check (ghostmessages._edited) leans on
        for comment in _load("ledger.json"):
            self.assertLessEqual(set(required), set(comment), comment["id"])
            self.assertIsInstance(comment["id"], int)
            self.assertIsInstance(comment["issue_url"], str)
            self.assertIsInstance(comment["user"]["login"], str)

    def test_ledger_lines_are_the_ticks_own(self):
        for comment in _load("ledger.json"):
            match = re.match(r"<!-- agent-ghost-message key=(\S+) outcome=(\S+) rule=(\S+) run=(\d+) -->\n```json\n(.*)\n```\n(.*)\Z",
                             comment["body"], re.S)
            self.assertIsNotNone(match)
            block = json.loads(match.group(5))
            self.assertEqual(comment["body"], ghostmessages.comment(match.group(1), match.group(2), match.group(3), int(match.group(4)), block,
                                                                    match.group(6)))


class TheFixture(unittest.TestCase):
    def test_ghost_channel(self):
        row = made()["channels"][GHOSTS]
        self.assertEqual((row["messages"], row["asks"], row["notes"], row["replies"], row["handoffs"]), (8, 3, 5, 2, 1))
        self.assertEqual((row["answered"], row["answered_linked"], row["answered_state_only"]), (3, 2, 1))
        self.assertEqual((row["receipt_only"], row["expired"], row["unanswered_open"], row["held"], row["not_delivered"]), (1, 1, 3, 0, 0))
        self.assertEqual(row["answer_latency"], {"n": 3, "median_min": 45.0, "p90_min": 120.0, "max_min": 120.0})
        self.assertEqual(row["delivery_latency"]["n"], 3)

    def test_other_channels(self):
        channels = made()["channels"]
        self.assertEqual(sorted(channels), [GHOSTS, "person: - -> fleet_task", "vector: - -> fleet_task"])
        person = channels["person: - -> fleet_task"]
        self.assertEqual((person["messages"], person["answered_state_only"], person["answer_latency"]["median_min"]), (1, 1, 12.0))
        self.assertEqual(channels["vector: - -> fleet_task"]["replies"], 1)

    def test_ledger_channel(self):
        ledger = made()["ledger"]
        self.assertEqual((ledger["messages"], ledger["questions"], ledger["handoffs"], ledger["fyis"], ledger["sent"], ledger["never"]),
                         (4, 1, 2, 1, 2, 2))
        self.assertEqual(ledger["rules"], {"to-ticket": 1, "ok": 1, "to-self": 1, "no-session": 1})

    def test_missing_coverage(self):
        coverage = "\n".join(made()["coverage"])
        for words in ("1 event(s) read twice", "1 message(s) with a state but no message.sent", "1 message(s) sent before the window",
                      "4 Messages ledger line(s) written again", "2 messages.json message(s) sent"):
            self.assertIn(words, coverage)

    def test_retries_and_order_change_nothing(self):
        first = made()
        events = _load("events.json")
        doubled = events + copy.deepcopy(events)
        random.Random(7873).shuffle(doubled)
        ledger = _load("ledger.json")
        again = made(doubled, ledger + copy.deepcopy(ledger))
        self.assertEqual(again["channels"], first["channels"])
        self.assertEqual(again["ledger"], first["ledger"])


class Rules(unittest.TestCase):
    def test_receipt_is_not_a_reply(self):
        events = [sent(1, "2026-12-29T10:00:00Z"), state(1, "2026-12-29T10:01:00Z", "delivered", 11), state(1, "2026-12-29T10:02:00Z", "read", 12)]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["answered"], row["receipt_only"], row["answer_latency"]["n"]), (0, 1, 0))
        self.assertEqual(row["delivery_latency"]["median_min"], 1.0)

    def test_receipt_then_linked_reply_out_of_order(self):
        events = [sent(2, "2026-12-29T10:20:00Z", frm="ses_" + "b" * 26, to="ses_" + "a" * 26, reply_to="msg_01" + "z" * 24),
                  state(1, "2026-12-29T10:01:00Z", "read", 12), sent(1, "2026-12-29T10:00:00Z")]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["answered_linked"], row["receipt_only"], row["answer_latency"]["median_min"]), (1, 0, 20.0))

    def test_the_askers_own_follow_up_answers_nothing(self):
        events = [sent(1, "2026-12-29T10:00:00Z", kind="ask"), sent(2, "2026-12-29T10:20:00Z", reply_to="msg_01" + "z" * 24)]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["asks"], row["replies"], row["answered"], row["unanswered_open"]), (1, 1, 0, 2))

    def test_an_acknowledged_steer_is_not_an_answer(self):
        # sessions/sessions.py `ghost_reply`: a steer's reply moves it to `acknowledged`, never `answered`.
        events = [sent(1, "2026-12-29T10:00:00Z", kind="steer"), state(1, "2026-12-29T10:01:00Z", "delivered", 11),
                  state(1, "2026-12-29T10:05:00Z", "acknowledged", 12)]
        for event in events:
            store._payload(event["type"], event["payload"])
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["steers"], row["acknowledged"], row["answered"], row["receipt_only"]), (1, 1, 0, 0))
        self.assertEqual(row["answer_latency"]["n"], 0)

    def test_a_follow_up_question_is_asked_and_answered(self):
        a, b = "ses_" + "a" * 26, "ses_" + "b" * 26
        events = [sent(1, "2026-12-29T10:00:00Z", kind="ask"), sent(2, "2026-12-29T10:10:00Z", frm=b, to=a, reply_to="msg_01" + "z" * 24),
                  sent(3, "2026-12-29T10:20:00Z", kind="ask", reply_to="msg_02" + "z" * 24),
                  sent(4, "2026-12-29T10:50:00Z", frm=b, to=a, reply_to="msg_03" + "z" * 24), state(3, "2026-12-29T11:00:00Z", "expired", 99)]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["messages"], row["asks"], row["replies"]), (4, 2, 3))
        # The first ask and the follow-up ask are both answered by a linked reply; the expiry after the answer changes nothing.
        self.assertEqual((row["answered_linked"], row["expired"], row["unanswered_open"]), (3, 0, 1))
        self.assertEqual(row["answer_latency"], {"n": 3, "median_min": 10.0, "p90_min": 30.0, "max_min": 30.0})

    def test_a_threaded_ask_that_expires_is_expired(self):
        events = [sent(1, "2026-12-29T10:00:00Z"), sent(2, "2026-12-29T10:10:00Z", kind="ask", reply_to="msg_01" + "z" * 24),
                  state(2, "2026-12-29T12:00:00Z", "expired", 99)]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["asks"], row["replies"], row["expired"]), (1, 1, 1))

    def test_both_copies_of_a_message_are_one(self):
        # sessions/sessions.py `send_message`: the receiver's event `message/<id>`, and for a ghost's session its own copy
        # `message/<id>/out` with `out: true`, the same payload otherwise.
        inbox = sent(1, "2026-12-29T10:00:00Z")
        own = copy.deepcopy(inbox)
        own.update(event_id="evt_o1", source={"adapter": "store", "key": inbox["source"]["key"] + "/out"})
        own["payload"]["out"] = True
        store._payload(own["type"], own["payload"])
        for events in ([inbox, own], [own, inbox]):
            out = ghostreplies.report(events, None, BOT, NOW)
            self.assertEqual(out["channels"][GHOSTS]["messages"], 1)
            self.assertEqual([line for line in out["coverage"] if "Messages ledger" not in line], [])  # neither a retry nor a gap

    def test_a_message_read_only_from_the_senders_copy_counts(self):
        own = sent(1, "2026-12-29T10:00:00Z")
        own["payload"]["out"] = True
        out = ghostreplies.report([own, state(1, "2026-12-29T10:30:00Z", "answered", 11)], None, BOT, NOW)
        self.assertEqual((out["channels"][GHOSTS]["messages"], out["channels"][GHOSTS]["answered"]), (1, 1))
        self.assertIn("1 message(s) read only from the sender's own copy", "\n".join(out["coverage"]))

    def test_an_unreadable_message_event_is_named(self):
        bad_time, no_id, no_payload = sent(1, "yesterday"), state(2, "2026-12-29T10:00:00Z", "read", 11), sent(3, "2026-12-29T10:00:00Z")
        del no_id["payload"]["message_id"]
        no_payload["payload"] = None
        out = ghostreplies.report([bad_time, no_id, no_payload, sent(4, "2026-12-29T10:00:00Z")], None, BOT, NOW)
        self.assertEqual(out["channels"][GHOSTS]["messages"], 1)
        self.assertIn("3 message event(s) that cannot be read", "\n".join(out["coverage"]))

    def test_an_answer_after_the_window_does_not_count(self):
        events = [sent(1, "2026-12-29T23:00:00Z"), state(1, "2026-12-30T01:00:00Z", "answered", 11)]
        row = ghostreplies.report(events, None, BOT, NOW)["channels"][GHOSTS]
        self.assertEqual((row["answered"], row["unanswered_open"]), (0, 1))

    def test_a_source_not_given_is_named(self):
        out = ghostreplies.report(None, None, BOT, NOW)
        self.assertEqual(out["channels"], {})
        self.assertIsNone(out["ledger"])
        self.assertEqual(len(out["coverage"]), 2)


class TheCommand(unittest.TestCase):
    def run_it(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = ghost_replies_report.main(list(args))
        return code, buf.getvalue()

    def test_no_bodies(self):
        paths = ["--events", os.path.join(FIXTURES, "events.json"), "--ledger", os.path.join(FIXTURES, "ledger.json"), "--now", "2026-12-30T00:00:00Z"]
        self.assertIn(WORDS, json.dumps(_load("ledger.json")))
        for extra in ([], ["--json"]):
            code, out = self.run_it(*paths, *extra)
            self.assertEqual(code, 0)
            self.assertNotIn(WORDS, out)
            self.assertNotIn("Fixture words", out)
        self.assertIn(ghostreplies.LEDGER_CHANNEL, self.run_it(*paths)[1])

    def test_bad_input_is_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_it("--now", "yesterday")[0], 2)
            self.assertEqual(self.run_it("--now", "2026-12-30T00:00:00Z", "--events", os.path.join(FIXTURES, "missing.json"))[0], 2)


if __name__ == "__main__":
    unittest.main()
