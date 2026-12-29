"""The engine's ledgers in the store (docs/sessions.md, "The ledgers in the
store", slice 1: Runs). The session store's run copies each line
of the Runs ledger's issues here through the broker's relay, whole and once
by its comment's id; the store keeps it append-only with its marker's fields
and who brought it, answers a later copy of the same line `duplicate` and of
other text `differs` (never rewriting), keeps each comparison with the
mirror, and reads the lines back by month, whole or as keys and digests.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402

START = ("<!-- agent-run kind=start repo=app issue=7 epoch=20261201T100000Z mode=new account=1 task=" + "a" * 32 + " run=4601 -->\n"
         "<!-- agent-start kind=start workflow=work.yml nonce=" + "b" * 32 + " inputs=" + "c" * 64 + " -->\napp#7: started")
HAND = "<!-- agent-hand workflow=work by=someone run=4602 -->\napp#8: started by hand by someone, not by the planner"
WRITER = {"workflow": "sessions-tick.yml", "run": 999101}


def line(comment_id=101, body=START, month="2026-12", at="2026-12-01T10:00:05Z", **more):
    return {"key": f"gh-{comment_id}", "comment_id": comment_id, "mirror_issue": 40, "month": month, "body": body, "author": "github-actions[bot]",
            "at": at, **more}


def batch(lines, check=None, writer=WRITER):
    return {"schema": 1, "ledger": "runs", "writer": dict(writer), "lines": lines, **({"check": check} if check is not None else {})}


CHECK = {"months": ["2026-11", "2026-12"], "mirror": 2, "held": 0, "missing": 2, "sent": 2, "failed": 0, "extra": 0, "differs": 0, "watermark": 102}


class Checks(unittest.TestCase):
    def test_a_line_s_marker_and_fields(self):
        marker, fields = S.ledger_fields(START)
        self.assertEqual(marker, "agent-run")
        self.assertEqual((fields["kind"], fields["repo"], fields["issue"], fields["run"]), ("start", "app", "7", "4601"))
        self.assertEqual(S.ledger_fields(HAND), ("agent-hand", {"workflow": "work", "by": "someone", "run": "4602"}))
        self.assertEqual(S.ledger_fields("<!-- agent-odd a=b c -->"), ("agent-odd", {}), "a first line that is not plain pairs: no fields, still a line")
        for other in ("A duplicate of #12, made while GitHub's issue list lagged.", "<!-- not-ours x=1 -->", ""):
            self.assertIsNone(S.ledger_fields(other))

    def test_a_good_batch(self):
        checked = S.check_ledger_lines(batch([line(), line(102, HAND)], CHECK))
        self.assertEqual([l["key"] for l in checked["lines"]], ["gh-101", "gh-102"])
        self.assertEqual(checked["lines"][0]["marker"], "agent-run")
        self.assertEqual(checked["writer"], {**WRITER, "place": "github"})
        self.assertEqual(checked["check"], CHECK)
        self.assertIsNotNone(S.check_ledger_lines(batch([], CHECK)), "a comparison alone")

    def test_a_bad_batch_is_refused_whole(self):
        for bad in (batch([line()], writer={"workflow": "lead.yml", "run": 1}), batch([line()], writer={"workflow": "tick.yml"}),
                    dict(batch([line()]), ledger="Waits"), dict(batch([line()]), schema=2), dict(batch([line()]), extra=1), batch([]),
                    batch([dict(line(), key="gh-999")]), batch([dict(line(), key="101")]), batch([dict(line(), other=1)]),
                    batch([line()] * (S.MAX_LEDGER_LINES + 1)), batch([line()], dict(CHECK, failed=-1)), batch([line()], dict(CHECK, months=[])),
                    batch([line()], {k: v for k, v in CHECK.items() if k != "extra"}), batch([line()], dict(CHECK, watermark=-1))):
            with self.subTest(bad=json.dumps(bad)[:120]):
                self.assertIsNone(S.check_ledger_lines(bad))

    def test_a_bad_line_is_refused_alone_and_said_why(self):
        checked = S.check_ledger_lines(batch([line(), line(102, body="not a marker"), line(103, body="<!-- agent-run x=1 -->\npassword: hunter2hunter2"),
                                              line(104, month="2026-13"), line(105, author="not a login!"), line(106, at="yesterday"),
                                              line(107, body="x" * (S.MAX_LEDGER_LINE_BYTES + 1))]))
        self.assertEqual([l.get("error", "") for l in checked["lines"]],
                         ["", "", "screened", "bad_month", "bad_author", "bad_time", "bad_body"])
        self.assertEqual((checked["lines"][1]["marker"], checked["lines"][1]["fields"]), (None, {}), "a plain line (an Accounts line) has no marker")

    def test_the_reviews_and_accounts_ledgers(self):
        for ledger in ("reviews", "accounts"):
            self.assertEqual(S.check_ledger_lines(dict(batch([line()]), ledger=ledger))["ledger"], ledger)
        usage = line(108, body="account 1 usage window=seven_day utilization=0.4100 resets=2026-12-04T00:00:00Z run=4700")
        self.assertIsNone(S.check_ledger_lines(dict(batch([usage]), ledger="accounts"))["lines"][0]["marker"])
        self.assertEqual(S.check_ledger_lines(dict(batch([line()]), ledger="plan_cost"))["ledger"], "plan_cost", "any ledger by its name (migration 074)")
        for bad in ("Plan cost", "plan-cost", "9runs", "x" * 41):
            self.assertIsNone(S.check_ledger_lines(dict(batch([line()]), ledger=bad)), bad)

    def test_a_page_cut(self):
        self.assertEqual(S.page_cut([5, 5, 5, 5], lambda n: n, budget=12), 2)
        self.assertEqual(S.page_cut([50, 5], lambda n: n, budget=12), 1, "one item over the budget alone still moves the reader on")
        self.assertEqual(S.page_cut([], lambda n: n, budget=12), 0)
        self.assertEqual(S.page_cut([1, 2], lambda n: n, budget=12), 2)

    def test_a_read(self):
        self.assertEqual(S.check_ledger_read({"schema": 1, "ledger": "runs", "months": ["2026-12", "2026-11"]}),
                         {"ledger": "runs", "months": ["2026-11", "2026-12"], "after": 0, "limit": 1000, "keys_only": False, "since": None})
        self.assertIsNotNone(S.check_ledger_read({"schema": 1, "ledger": "accounts", "months": ["2026-12"], "since": "2026-11-25T00:00:00Z"})["since"])
        for bad in ({"schema": 1, "ledger": "runs", "months": []}, {"schema": 1, "ledger": "runs", "months": ["2026-12", "2026-12"]},
                    {"schema": 1, "ledger": "runs", "months": ["2026-12"], "limit": S.MAX_LEDGER_READ + 1},
                    {"schema": 1, "ledger": "runs", "months": ["2026-12"], "keys_only": 1}, {"schema": 1, "ledger": "Waits", "months": ["2026-12"]},
                    {"schema": 1, "ledger": "accounts", "months": ["2026-12"], "since": "last week"},
                    {"schema": 1, "ledger": "runs", "months": ["2026-12"], "after": -1}):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_ledger_read(bad))

    def test_a_direct_line(self):
        # Migration 087: a line the tick wrote to the store itself, with no comment.
        tick = {"workflow": "tick.yml", "run": 999102}
        direct = {"key": "st-" + "a" * 32, "month": "2026-12", "body": START, "author": "github-actions[bot]", "at": "2026-12-01T10:00:05Z"}
        checked = S.check_ledger_lines(batch([direct, line()], writer=tick))
        self.assertEqual([(l["key"], l.get("error", "")) for l in checked["lines"]], [("st-" + "a" * 32, ""), ("gh-101", "")])
        self.assertIsNone(checked["lines"][0]["mirror_issue"])
        # Only the tick writes one; each reads as the engine's bot; it names no comment and no issue.
        self.assertEqual(S.check_ledger_lines(batch([direct]))["lines"][0]["error"], "not_a_direct_writer", "the session store's run copies comments")
        self.assertEqual(S.check_ledger_lines(batch([dict(direct, author="someone")], writer=tick))["lines"][0]["error"], "not_direct")
        self.assertEqual(S.check_ledger_lines(batch([dict(direct, mirror_issue=40)], writer=tick))["lines"][0]["error"], "not_direct")
        for bad in (dict(direct, comment_id=101), dict(direct, comment_id=None), dict(direct, key="st-" + "A" * 32), dict(direct, key="st-abc")):
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_ledger_lines(batch([bad], writer=tick)), "a direct line names no comment; its key is 32 hex")
        self.assertEqual(S.ledger_line_id("gh-101", 7), 101)
        self.assertEqual(S.ledger_line_id("st-" + "a" * 32, 7), S.DIRECT_ID_BASE + 7)
        # A read leaves them out unless it asks.
        self.assertNotIn("direct", S.check_ledger_read({"schema": 1, "ledger": "runs", "months": ["2026-12"]}))
        self.assertEqual(S.check_ledger_read({"schema": 1, "ledger": "runs", "months": ["2026-12"], "direct": "only"})["direct"], "only")
        self.assertIsNone(S.check_ledger_read({"schema": 1, "ledger": "runs", "months": ["2026-12"], "direct": True}))

    def test_since_when_the_lines_have_matched(self):
        def row(at, failed=0, extra=0, differs=0, watermark=900):
            from datetime import datetime, timezone
            return (datetime.fromisoformat(at).replace(tzinfo=timezone.utc), ["2026-12"], 5, 5, 0, 0, failed, extra, differs, watermark)
        summary = S.ledger_check_summary([row("2026-12-03T10:00:00"), row("2026-12-02T10:00:00"), row("2026-12-01T10:00:00", extra=1)])
        self.assertEqual((summary["matched_since"], summary["matching"]), ("2026-12-02T10:00:00Z", 2))
        self.assertEqual(summary["latest"]["at"], "2026-12-03T10:00:00Z")
        self.assertIsNone(S.ledger_check_summary([row("2026-12-03T10:00:00", differs=1)])["matched_since"])
        self.assertEqual(S.ledger_check_summary([]), {"latest": None, "matched_since": None, "matching": 0, "complete": None})
        # The last complete copy: the newest comparison with no line failed, and its watermark.
        complete = S.ledger_check_summary([row("2026-12-03T10:00:00", failed=2, watermark=950), row("2026-12-02T10:00:00", extra=1, watermark=900)])
        self.assertEqual(complete["complete"], {"at": "2026-12-02T10:00:00Z", "watermark": 900, "months": ["2026-12"]})

    def test_the_writers_routes(self):
        for route in ("/v1/ledger/lines", "/v1/ledger/read"):
            self.assertEqual(S.WRITER_ROUTES[route], "POST")
            self.assertIn(route, S.WRITER_BODY_LIMITS)

    def test_the_migration_is_append_only(self):
        with open(os.path.join(S.MIGRATIONS, "066_ledger_line.sql"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("GRANT SELECT, INSERT ON ledger_line TO sessions_app;", text)
        self.assertNotIn("UPDATE ON ledger_line", text)
        self.assertNotIn("DELETE ON ledger_line", text)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LedgerTest(T.DatabaseCase):
    def send(self, body, token="writer_broker"):
        status, answer = self.writer.handle("POST", "/v1/ledger/lines", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"},
                                            "192.0.2.1", json.dumps(body).encode())[:2]
        return status, answer

    def read(self, **ask):
        status, answer = self.writer.handle("POST", "/v1/ledger/read", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                            "192.0.2.1", json.dumps({"schema": 1, "ledger": "runs", **ask}).encode())[:2]
        return status, answer

    def test_kept_once_never_rewritten_and_read_back_as_the_mirror_has_it(self):
        # Months of their own: the other tests' lines are in 2026-12.
        june, may = "2025-06", "2025-05"
        status, answer = self.send(batch([line(month=june), line(102, HAND, month=may, at="2025-05-31T23:00:00Z")], dict(CHECK, months=[may, june])))
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["kept", "kept"])
        again = self.send(batch([line(month=june), line(101, body=START + " (edited)", month=june)]))[1]
        self.assertEqual([r["result"] for r in again["results"]], ["duplicate", "differs"], "the same key with other text is never kept over the first")
        status, read = self.read(months=[june, may])
        self.assertEqual(status, 200, read)
        self.assertEqual([(l["key"], l["body"], l["author"], l["writer"], l["month"]) for l in read["lines"]],
                         [("gh-101", START, "github-actions[bot]", WRITER, june), ("gh-102", HAND, "github-actions[bot]", WRITER, may)])
        self.assertEqual(read["lines"][0]["at"], "2026-12-01T10:00:05Z")
        self.assertEqual(read["check"]["latest"]["months"], [may, june])
        self.assertIsNotNone(read["check"]["matched_since"])
        self.assertEqual(read["check"]["complete"]["watermark"], 102)
        keys = self.read(months=[june], keys_only=True)[1]
        self.assertEqual(keys["lines"], [{"seq": read["lines"][0]["seq"], "key": "gh-101", "sha256": hashlib.sha256(START.encode()).hexdigest()}])
        first = self.read(months=[june, may], limit=1)[1]
        self.assertTrue(first["more"])
        rest = self.read(months=[june, may], after=first["next"])[1]
        self.assertEqual([l["key"] for l in rest["lines"]], ["gh-102"])
        self.assertFalse(rest["more"])

    def test_a_refused_line_does_not_stop_the_others(self):
        answer = self.send(batch([line(201, body="<!-- agent-run x=1 -->\ntoken=abcdefghijklmnop"), line(202)]))[1]
        self.assertEqual([(r["result"], r.get("why")) for r in answer["results"]], [("refused", "screened"), ("kept", None)])

    def test_an_accounts_line_and_a_window_by_time(self):
        usage = "account 1 usage window=seven_day utilization=0.4100 resets=2026-12-04T00:00:00Z run=4700"
        old, new = line(401, body=usage, month="2025-04", at="2025-04-01T00:00:00Z"), line(402, body=usage + " ", month="2025-04", at="2025-04-20T00:00:00Z")
        answer = self.send(dict(batch([old, new]), ledger="accounts"))[1]
        self.assertEqual([r["result"] for r in answer["results"]], ["kept", "kept"])
        status, read = self.read(ledger="accounts", months=["2025-04"], since="2025-04-10T00:00:00Z")
        self.assertEqual(status, 200, read)
        self.assertEqual([l["key"] for l in read["lines"]], ["gh-402"], "only the lines written since then")
        self.assertEqual(self.read(months=["2025-04"])[1]["lines"], [], "each ledger its own lines")

    def test_direct_lines_are_read_only_when_asked(self):
        march = "2025-03"
        tick = {"workflow": "tick.yml", "run": 999103}
        direct = {"key": "st-" + "b" * 32, "month": march, "body": START, "author": "github-actions[bot]", "at": "2025-03-01T10:00:05Z"}
        answer = self.send(batch([line(501, month=march, at="2025-03-01T10:00:04Z"), direct], writer=tick))[1]
        self.assertEqual([r["result"] for r in answer["results"]], ["kept", "kept"])
        self.assertEqual(self.send(batch([direct], writer=tick))[1]["results"][0]["result"], "duplicate", "kept once by its key")
        plain = self.read(months=[march])[1]
        self.assertEqual([l["key"] for l in plain["lines"]], ["gh-501"], "a reader from before direct lines never sees one")
        self.assertEqual([l["key"] for l in self.read(months=[march], keys_only=True)[1]["lines"]], ["gh-501"], "nor does the copy's comparison")
        only = self.read(months=[march], direct="only")[1]["lines"]
        self.assertEqual([(l["key"], l["direct"], l["author"], l["mirror_issue"], l["writer"]) for l in only],
                         [("st-" + "b" * 32, True, "github-actions[bot]", None, tick)])
        self.assertEqual(only[0]["comment_id"], S.DIRECT_ID_BASE + only[0]["seq"])
        both = self.read(months=[march], direct="include")[1]["lines"]
        self.assertEqual([l["key"] for l in both], ["gh-501", "st-" + "b" * 32])

    def test_a_page_stays_under_its_bytes_whatever_the_limit(self):
        """control#2870: on 2026-12-16 a work run's first page of the Tracker
        ledger (1,000 lines) was over the broker's 1 MB and refused twice. The
        store cuts a page at STORE_PAGE_BYTES instead, with `more`."""
        august = "2025-08"
        big = [line(600 + n, body=f"<!-- agent-run kind=start repo=app issue={n} run=46{n:02d} -->\n" + "y" * 1000, month=august) for n in range(1, 8)]
        self.assertEqual({r["result"] for r in self.send(batch(big))[1]["results"]}, {"kept"})
        saved = S.STORE_PAGE_BYTES
        S.STORE_PAGE_BYTES = 3000           # about two lines of 1.3 KB a page
        try:
            keys, after = [], 0
            for _ in range(8):
                status, page = self.read(months=[august], after=after, limit=1000)
                self.assertEqual(status, 200, page)
                self.assertLessEqual(len(json.dumps(page["lines"])), 3000 + 1500, "a page is cut near its bytes, never at the limit asked")
                keys += [l["key"] for l in page["lines"]]
                after = page["next"]
                if not page["more"]:
                    break
            self.assertEqual(keys, [f"gh-{600 + n}" for n in range(1, 8)], "every line once, in order")
        finally:
            S.STORE_PAGE_BYTES = saved

    def test_a_read_with_no_turn_in_time_is_answered_503(self):
        # The store-wide line for whole-ledger reads (FairGate) is full: 503 at once, as the broker relays.
        with mock.patch.object(self.store.ledger_gate, "turn", side_effect=S.Busy()):
            self.assertEqual(self.read(months=["2026-12"])[0], 503)
        self.assertEqual(self.read(months=["2026-12"])[0], 200, "and served once there is room")

    def test_only_the_relay_writes_and_reads_them(self):
        self.assertEqual(self.send(batch([line(301)]), token="writer_lead_bromigos")[0], 403)
        status, _answer = self.writer.handle("POST", "/v1/ledger/read", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"},
                                             "192.0.2.1", json.dumps({"schema": 1, "ledger": "runs", "months": ["2026-12"]}).encode())[:2]
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
