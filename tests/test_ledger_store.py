"""The Runs ledger in the session store (docs/sessions.md, "The ledgers in the
store", slice 1).

What these tests hold:

  * A line in the store reads exactly as its mirror's comment: every reader
    of today's lines (markers.run_entries and its kin, starts.records) gets
    the same fields from either (`SameFields`).
  * Only the bot's comments that begin with a ledger marker are lines; each
    is keyed by its comment's id, in the month of the issue it is on
    (`MirrorLines`).
  * The session store's run copies every line the store lacks, once: the
    first run is the backfill of both months, a second sends nothing, and a
    store that already holds a line answers `duplicate` (`Copy`).
  * The comparison: what the store kept, and a line deleted or edited on the
    mirror since, is said, kept in the store and warned about (`Compare`).
  * A store or broker that cannot be reached, or a mirror that cannot be
    read, never fails the run and is never taken for a mismatch
    (`NotReached`).
  * A line the store refuses by its own check (its screen, its limit) is
    noted in the store's own ledger of such lines, and the copy is complete
    for every other line: it moves past it instead of stalling; a line that
    could not be noted is failed, as before (`Refused`).

No network: GitHub and the broker (with a store behind it that keeps each
key once, as sessions/sessions.py does) are fakes."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
import urllib.parse
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
from agentlib import ledgerstore, markers, starts, trackeritems  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

from test_session_tick import Fixture, ledger_comment, store as store_module  # noqa: E402

BROKER = "http://broker:8080"


class LedgerStore:
    """The store's ledger routes behind the broker, per ledger: each key
    kept once, append-only (the same text again `duplicate`, other text
    `differs`), each comparison kept (the newest complete one said back on
    a read, with its time), keys and digests read back in pages, by month
    and, with `since`, by when each line was written. `lines`, `checks` and
    `posts` are the Runs ledger's."""

    def __init__(self, page=2000):
        self.by_ledger: dict = {}   # ledger -> {"lines": {key: line}, "checks": [check], "posts": n}
        self.page = page
        self.down = False
        self.at = "2026-11-27T19:55:00Z"
        self.sources: dict = {}     # ledger -> its intervals, once it left `github`

    def ledger(self, name: str) -> dict:
        return self.by_ledger.setdefault(name, {"lines": {}, "checks": [], "posts": 0})

    @property
    def lines(self) -> dict:
        return self.ledger("runs")["lines"]

    @property
    def checks(self) -> list:
        return self.ledger("runs")["checks"]

    @property
    def posts(self) -> int:
        return self.ledger("runs")["posts"]

    def answer(self, request, max_bytes=None, timeout=None):
        if self.down:
            raise OSError("the broker went away")
        path = urllib.parse.urlsplit(request.full_url).path
        body = json.loads(request.data)
        if path.startswith("/v1/sessions/runs"):
            # The runs kept once (tests/test_runs_kept.py): none here.
            return 200, {"schema": 1, "repo": body.get("repo"), "runs": [], "jobs": {}, "results": [], "next": 0, "more": False, "count": 0}
        held_ledger = self.ledger(body["ledger"])
        if path == "/v1/sessions/ledger/read":
            # Direct lines (`st-` keys, migration 087) only when asked for, as the store reads them.
            direct = body.get("direct", "exclude")
            ordered = sorted((line for line in held_ledger["lines"].values() if line["month"] in body["months"]
                              and (not body.get("since") or line["at"] >= body["since"])
                              and (direct == "include" or line["key"].startswith("st-") == (direct == "only"))), key=lambda line: line["seq"])
            after = [line for line in ordered if line["seq"] > body["after"]]
            page = after[: min(self.page, body["limit"])]
            complete = next((dict(c, at=self.at) for c in reversed(held_ledger["checks"]) if not c["failed"]), None)
            return 200, {"schema": 1, "ledger": body["ledger"], "more": len(after) > len(page), "next": page[-1]["seq"] if page else body["after"],
                         "lines": [{"seq": line["seq"], "key": line["key"], "sha256": hashlib.sha256(line["body"].encode()).hexdigest()} if body.get("keys_only") else dict(line)
                                   for line in page],
                         "check": {"complete": complete}, **({"sources": self.sources[body["ledger"]]} if body["ledger"] in self.sources else {})}
        if path == "/v1/sessions/ledger":
            held_ledger["posts"] += 1
            results = []
            for line in body["lines"]:
                held = held_ledger["lines"].get(line["key"])
                if held is None:
                    held_ledger["lines"][line["key"]] = dict(line, seq=len(held_ledger["lines"]) + 1, writer={"workflow": "sessions-tick.yml", "run": 999101})
                    results.append({"key": line["key"], "result": "kept"})
                else:
                    results.append({"key": line["key"], "result": "duplicate" if held["body"] == line["body"] else "differs"})
            if body.get("check") is not None:
                held_ledger["checks"].append(body["check"])
            return 200, {"schema": 1, "ledger": body["ledger"], "results": results}
        return 404, {}


class Base(Fixture):
    def setUp(self):
        super().setUp()
        self.store = LedgerStore()

    def reader(self):
        return session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)

    def copy(self, reader=None, answer=None):
        reader = reader or self.reader()
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer or self.store.answer):
            said = session_tick.copy_ledger_or_warn(reader, BROKER)
        return said, reader

    def bot_lines(self):
        return [c for c in self.gh.comment_map[(fg.CONTROL, 23)] if (c.get("user") or {}).get("login") == ACTIONS_BOT]


class DirectLines(Base):
    def test_the_direct_lines_are_compared_with_the_comments(self):
        from agentlib import ledgerdirect
        comments = [c for c in self.bot_lines() if c.get("id")]
        self.assertTrue(comments)
        runs = self.store.ledger("runs")["lines"]
        twin = ledgerdirect.direct_key(comments[0]["id"])
        runs[twin] = {"key": twin, "body": comments[0]["body"], "month": "2026-11", "at": comments[0]["created_at"], "seq": 9001}
        said, reader = self.copy()
        self.assertIn("direct lines: 1 of the mirror's", said)
        self.assertNotIn("Runs ledger has", " ".join(reader.warnings))
        orphan = "st-" + "e" * 32
        runs[orphan] = {"key": orphan, "body": "x", "month": "2026-11", "at": comments[0]["created_at"], "seq": 9002}
        said, reader = self.copy()
        self.assertIn("1 without one", said)
        self.assertIn("direct line(s) in the store with no comment in the mirror", " ".join(reader.warnings))
        # Kept there alone while GitHub was down and the ledger `dual`: no orphan, and none after it went back to GitHub.
        self.store.sources["runs"] = [{"source": "github", "from": None, "to": "2026-11-20T00:00:00Z"}, {"source": "dual", "from": "2026-11-20T00:00:00Z", "to": "2026-11-27T00:00:00Z"},
                                      {"source": "github", "from": "2026-11-27T00:00:00Z", "to": None}]
        said, reader = self.copy()
        self.assertNotIn("without one", said)
        self.assertNotIn("Runs ledger has", " ".join(reader.warnings))


class SameFields(Base):
    def test_every_reader_reads_the_stores_lines_as_the_mirrors(self):
        self.copy()
        mirror = self.gh.comment_map[(fg.CONTROL, 23)]
        stored = ledgerstore.as_comments([dict(line, comment_id=int(line["key"][3:])) for line in self.store.lines.values()])
        self.assertEqual(markers.run_entries(stored, ACTIONS_BOT), markers.run_entries(mirror, ACTIONS_BOT))
        self.assertEqual(markers.review_starts(stored, ACTIONS_BOT), markers.review_starts(mirror, ACTIONS_BOT))
        self.assertEqual(starts.records(stored), starts.records(mirror))
        self.assertGreater(len(markers.run_entries(stored, ACTIONS_BOT)), 3)

    def test_the_text_is_whole_and_the_time_is_the_comments(self):
        self.copy()
        for comment in self.bot_lines():
            line = self.store.lines[f"gh-{comment['id']}"]
            self.assertEqual((line["body"], line["at"], line["author"], line["mirror_issue"]), (comment["body"], comment["created_at"], ACTIONS_BOT, 23))


class MirrorLines(unittest.TestCase):
    def test_only_the_bots_marked_comments_keyed_by_id_in_their_issues_month(self):
        comments = [ledger_comment("<!-- agent-run kind=start repo=app issue=1 epoch=0 run=5 -->\nx", 11, 40),
                    ledger_comment("<!-- agent-run kind=start repo=app issue=1 epoch=0 run=5 -->\nx", 12, 40, user=fg.OWNER),
                    ledger_comment("A duplicate of #39, made while GitHub's issue list lagged.", 13, 40),
                    ledger_comment("<!-- agent-hand workflow=work by=someone run=6 -->\nhand", 14, 41, at="2026-12-01T00:00:01Z")]
        lines = ledgerstore.mirror_lines(comments, {40: "Runs 2026-11", 41: "Runs 2026-11"})
        self.assertEqual([(l["key"], l["month"], l["mirror_issue"]) for l in lines], [("gh-11", "2026-11", 40), ("gh-14", "2026-11", 41)],
                         "a line written just after midnight on November's issue is November's, as the planner reads it")
        self.assertEqual(ledgerstore.mirror_lines(comments[3:])[0]["month"], "2026-12", "no title known: the month it was written")

    def test_months_and_titles(self):
        from datetime import datetime, timezone
        self.assertEqual(ledgerstore.months_back(datetime(2026, 1, 3, tzinfo=timezone.utc)), ["2026-01", "2025-12"])
        self.assertEqual(ledgerstore.month_of_title("Runs 2026-12"), "2026-12")
        self.assertIsNone(ledgerstore.month_of_title("Runs"))

    def test_posts_are_bounded(self):
        line = {"key": "gh-1", "comment_id": 1, "mirror_issue": 1, "month": "2026-11", "body": "<!-- agent-run x=1 -->", "author": ACTIONS_BOT,
                "at": "2026-11-01T00:00:00Z"}
        posts = ledgerstore.batches([dict(line, key=f"gh-{n}", comment_id=n) for n in range(1, 1001)])
        self.assertEqual([len(p) for p in posts], [400, 400, 200])
        self.assertEqual(ledgerstore.batches([dict(line, body="<!-- agent-run x=1 -->" + "x" * 70000)]), [], "over the store's limit: left out")


class Copy(Base):
    def test_the_first_run_is_the_backfill_and_the_second_sends_nothing(self):
        said, reader = self.copy()
        self.assertEqual(sorted(self.store.lines), sorted(f"gh-{c['id']}" for c in self.bot_lines()))
        self.assertNotIn("gh-9203", self.store.lines, "a person's comment is no line")
        self.assertIn("it matches the mirror", said)
        self.assertEqual(reader.warnings, [])
        first = self.store.checks[-1]
        self.assertEqual((first["mirror"], first["held"], first["missing"], first["sent"], first["failed"]), (7, 0, 7, 7, 0))
        self.assertEqual(first["watermark"], 9208, "the newest comment id the mirror had")
        posts = self.store.posts
        said, _reader = self.copy()
        self.assertEqual(self.store.posts, posts + 1, "the comparison only")
        self.assertEqual((self.store.checks[-1]["held"], self.store.checks[-1]["missing"]), (7, 0))

    def test_a_new_line_is_copied_on_the_next_run(self):
        self.copy()
        self.gh.comment_map[(fg.CONTROL, 23)].append(ledger_comment(fg.started("app", 30)["body"], 9209, 23))
        self.copy()
        self.assertIn("gh-9209", self.store.lines)
        self.assertEqual(self.store.checks[-1]["missing"], 1)

    def test_the_read_of_keys_goes_in_pages(self):
        self.store.page = 3
        self.copy()
        self.copy()
        self.assertEqual(self.store.checks[-1]["held"], 7)
        self.assertEqual(self.store.checks[-1]["missing"], 0)

    def test_one_read_of_the_mirror_a_run(self):
        reader = self.reader()
        # What the run's events read already (read_ledgers): the ledgers it reads whole.
        for name in ledgerstore.READ_WHOLE:
            reader.comments(ledgerstore.LEDGERS[name], ledgerstore.months_of(name))
        calls = []
        real = self.gh.comments
        self.gh.comments = lambda *a, **k: calls.append(a) or real(*a, **k)
        self.copy(reader)
        self.assertEqual(calls, [], "the events and the copy read the same Runs and Reviews comments (this fixture has no Accounts issue)")


class Compare(Base):
    def test_a_comment_deleted_or_edited_since_is_said_and_kept(self):
        self.copy()
        comments = self.gh.comment_map[(fg.CONTROL, 23)]
        comments[0] = dict(comments[0], body=comments[0]["body"] + " (edited)")
        del comments[1]
        said, reader = self.copy()
        check = self.store.checks[-1]
        self.assertEqual((check["extra"], check["differs"]), (1, 1))
        self.assertIn("does not match", said)
        self.assertTrue(any("does not match its mirror" in w for w in reader.warnings))

    def test_a_line_the_store_refuses_is_counted_as_not_kept(self):
        def refusing(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/ledger") and json.loads(request.data)["lines"]:
                lines = json.loads(request.data)["lines"]
                return 200, {"schema": 1, "ledger": "runs", "results": [{"key": l["key"], "result": "refused", "why": "screened"} for l in lines]}
            return self.store.answer(request, max_bytes, timeout)

        said, reader = self.copy(answer=refusing)
        self.assertEqual(self.store.checks[-1]["failed"], 7)
        self.assertIn("7 not kept (7 screened)", said)


class Refused(Base):
    """ticket 1276: one screened line on every run held the Reviews copy back
    from 08:04Z, and every store-first reader fell back to the whole ledger."""

    SCREENED = "<!-- agent-contract kind=original repo=app issue=30 run=4700 -->\ncheck: DSN=\"host=127.0.0.1 user=postgres password=not-a-real-one dbname=x\""

    def setUp(self):
        super().setUp()
        self.gh.comment_map[(fg.CONTROL, 23)].insert(3, ledger_comment(self.SCREENED, 9150, 23))

    def screening(self, request, max_bytes=None, timeout=None):
        """The store's screen (sessions.py check_ledger_lines): a line it would change is refused, the rest of the batch kept."""
        body = json.loads(request.data)
        if request.full_url.endswith("/v1/sessions/ledger") and body["lines"]:
            refused = [line for line in body["lines"] if "password=" in line["body"]]
            answer = self.store.answer(_request(request, dict(body, lines=[line for line in body["lines"] if line not in refused])))
            results = {r["key"]: r for r in answer[1]["results"]}
            return 200, {"schema": 1, "ledger": body["ledger"],
                         "results": [results.get(line["key"]) or {"key": line["key"], "result": "refused", "why": "screened"} for line in body["lines"]]}
        return self.store.answer(request, max_bytes, timeout)

    def test_a_batch_with_one_screened_line_still_advances_the_copy(self):
        said, reader = self.copy(answer=self.screening)
        check = self.store.checks[-1]
        self.assertNotIn("gh-9150", self.store.lines)
        self.assertEqual((check["missing"], check["sent"], check["failed"], check["watermark"]), (8, 7, 0, 9208),
                         "the screened line is not failed: the copy is complete to the newest line")
        (note,) = self.store.ledger(ledgerstore.REFUSED_LEDGER)["lines"].values()
        self.assertEqual((note["key"], note["month"], note["at"]), ("gh-9150", "2026-11", self.gh.comment_map[(fg.CONTROL, 23)][3]["created_at"]))
        self.assertNotIn("password", note["body"], "the note names the line, never its text")
        self.assertEqual(ledgerstore.refused_entries([dict(note, comment_id=9150)]),
                         {"runs": [{"id": 9150, "issue": 23, "month": "2026-11", "at": note["at"], "why": "screened"}]})
        self.assertTrue(any("comment 9150 (screened)" in w and "read from GitHub alone" in w for w in reader.warnings), reader.warnings)
        self.assertFalse([w for w in reader.warnings if "does not match" in w and "Runs" in w])
        self.assertIn("every other line matches the mirror", said)
        # The next run: refused again, noted already, and complete again to its newest line.
        self.gh.comment_map[(fg.CONTROL, 23)].append(ledger_comment(fg.started("app", 30)["body"], 9209, 23))
        self.copy(answer=self.screening)
        self.assertEqual((self.store.checks[-1]["failed"], self.store.checks[-1]["watermark"]), (0, 9209))
        self.assertEqual(len(self.store.ledger(ledgerstore.REFUSED_LEDGER)["lines"]), 1, "noted once")

    def test_what_stands_for_it_on_the_forge_is_written_once_without_the_value(self):
        """The forge has no GitHub to read a refused line from: its text goes into a ledger beside the notes, the value cut out."""
        def cut(request, max_bytes=None, timeout=None):
            if json.loads(request.data).get("ledger") == ledgerstore.CUT_LEDGER:
                self.assertNotIn(b"not-a-real-one", request.data)
                return self.store.answer(request, max_bytes, timeout)
            return self.screening(request, max_bytes, timeout)

        _said, reader = self.copy(answer=cut)
        self.assertEqual(self.store.ledger(ledgerstore.CUT_LEDGER)["lines"], {}, "GitHub's answer was no comment: nothing stands for the line")
        self.assertTrue([w for w in reader.warnings if "a run on the forge could not read" in w])
        (refused,) = [c for c in self.bot_lines() if c["id"] == 9150]
        self.gh.searches = {f"repos/{reader.cfg.org}/{fg.CONTROL}/issues/comments/9150": refused}
        for _ in range(2):
            _said, reader = self.copy(answer=cut)
            (line,) = self.store.ledger(ledgerstore.CUT_LEDGER)["lines"].values()
            self.assertEqual(line["key"], "gh-9150")
            self.assertIn("password=[CUT]  dbname=x", line["body"])
            self.assertEqual([w for w in reader.warnings if "a run on the forge could not read" in w], [])

    def test_one_the_store_refuses_even_so_is_said(self):
        (refused,) = [c for c in self.bot_lines() if c["id"] == 9150]
        self.gh.searches = {f"repos/{fg.cfg().org}/{fg.CONTROL}/issues/comments/9150": refused}
        _said, reader = self.copy(answer=lambda request, max_bytes=None, timeout=None: (200, {"schema": 1, "ledger": "x", "results": [{"key": "gh-9150", "result": "refused", "why": "screened"}]})
                                  if json.loads(request.data).get("ledger") == ledgerstore.CUT_LEDGER and json.loads(request.data).get("lines") else self.screening(request, max_bytes, timeout))
        self.assertTrue([w for w in reader.warnings if "comment 9150 of the Runs ledger" in w and "a run on the forge could not read" in w], reader.warnings)

    def test_the_real_store_keeps_what_stands_for_every_kind(self):
        """Each shape its screen knows, in the texts of 2026-12-24's six lines; a tracker item is still one its reader takes."""
        writer, entry = {"workflow": "sessions-tick.yml", "run": 1}, {"id": 9150, "issue": 23, "month": "2026-11", "at": "2026-11-03T10:00:00Z", "why": "screened"}
        made = trackeritems.item("finding/7fadb7f3f8d281c3/20261224", "BROMI", "CI fails", 'It ran `db "password=postgres1" "token": "abcdefgh12345678"`, password=postgres2\n\nnext one')
        item = trackeritems.comment("plane", "schedule:ci-doctor", 7, made, "a note")
        for body in ('<!-- agent-contract x=1 -->\ncheck: DSN="host=1 password=postgres1 dbname=postgres" python3 -m unittest', "a sk-" + "a" * 40, "gh" + "p_" + "A1" * 20,
                     "-----BEGIN " + "PRIVATE KEY-----\nabc", "api_key: 'abcdefghijkl;mnop&qr'", "postgres" + "://user:hunter2hunter2" + "@db.corp.com/x", item):
            with self.subTest(body=body[:40]):
                line = {"key": "gh-9150", "comment_id": 9150, "mirror_issue": 23, "month": "2026-11", "body": body, "author": ACTIONS_BOT, "at": entry["at"]}
                asked = {"schema": 1, "ledger": "tracker", "writer": writer}
                self.assertEqual(store_module.check_ledger_lines({**asked, "lines": [line]})["lines"][0].get("error"), "screened")
                stands = ledgerstore.cut_line(entry, {"id": 9150, "body": body, "user": {"login": ACTIONS_BOT}, "created_at": entry["at"], "updated_at": entry["at"]}, "tracker")
                self.assertNotIn("error", store_module.check_ledger_lines({**asked, "ledger": ledgerstore.CUT_LEDGER, "lines": [stands]})["lines"][0])
                if body.startswith("<!--"):
                    self.assertEqual(stands["body"].split("\n")[0], body.split("\n")[0], "its marker as it was")
                if body is item:
                    comment = {"id": 9150, "body": stands["body"], "user": {"login": ACTIONS_BOT}, "created_at": entry["at"]}
                    self.assertEqual([read["key"] for read in trackeritems.lines([comment], ACTIONS_BOT)], [made["key"]])

    def test_the_store_keeps_the_note_and_refuses_the_line(self):
        """The real store's check (sessions/sessions.py): the screened line refused, its note a line it keeps."""
        (screened,) = [line for line in ledgerstore.mirror_lines(self.gh.comment_map[(fg.CONTROL, 23)]) if line["comment_id"] == 9150]
        note = ledgerstore.refused_line(ledgerstore.refused_entry(screened, "screened"), "runs")
        writer = {"workflow": "sessions-tick.yml", "run": 1}
        checked = store_module.check_ledger_lines({"schema": 1, "ledger": "runs", "writer": writer, "lines": [screened]})
        self.assertEqual(checked["lines"][0].get("error"), "screened")
        checked = store_module.check_ledger_lines({"schema": 1, "ledger": ledgerstore.REFUSED_LEDGER, "writer": writer, "lines": [note]})
        self.assertEqual((checked["lines"][0].get("error"), checked["lines"][0]["marker"]), (None, "agent-ledger-refused"))

    def test_a_line_that_cannot_be_noted_is_failed_as_before(self):
        def no_notes(request, max_bytes=None, timeout=None):
            if json.loads(request.data).get("ledger") == ledgerstore.REFUSED_LEDGER:
                return 503, {}
            return self.screening(request, max_bytes, timeout)

        said, reader = self.copy(answer=no_notes)
        self.assertEqual(self.store.checks[-1]["failed"], 1, "not noted: no copy counts complete without it")
        self.assertIn("1 not kept (1 screened)", said)

    def test_a_line_over_the_stores_limit_is_noted_too(self):
        long = "<!-- agent-run kind=note -->\n" + "x" * ledgerstore.MAX_LINE_BYTES
        self.gh.comment_map[(fg.CONTROL, 23)].insert(4, ledger_comment(long, 9151, 23))
        self.copy(answer=self.screening)
        notes = self.store.ledger(ledgerstore.REFUSED_LEDGER)["lines"]
        self.assertEqual(sorted(notes), ["gh-9150", "gh-9151"])
        self.assertIn("why=too_long", notes["gh-9151"]["body"])
        self.assertEqual(self.store.checks[-1]["failed"], 0)


def _request(request, body):
    """The same request with another body."""
    import urllib.request
    return urllib.request.Request(request.full_url, data=json.dumps(body).encode(), method="POST")


class ReviewsAndAccounts(Base):
    """Slice 2: the Reviews ledger copied whole like Runs, the Accounts ledger
    over its window, its plain lines kept, and every bot comment a line but
    the note on a duplicate issue."""

    def setUp(self):
        super().setUp()
        usage = "account 1 usage window=seven_day utilization=0.4100 resets=2026-12-04T00:00:00Z run={run}"
        self.gh.state_issue("Accounts", 25, [ledger_comment(usage.format(run=1), 9401, 25, at=fg.ago(days=10)),        # older than the window
                                             ledger_comment(usage.format(run=2), 9402, 25, at=fg.ago(days=2)),
                                             ledger_comment(usage.format(run=3), 9403, 25, at=fg.ago(hours=1)),
                                             ledger_comment("A duplicate of #26, made while GitHub's issue list lagged. Its lines are still read.", 9404, 25,
                                                            at=fg.ago(hours=1))])

    def test_the_reviews_ledger_whole_and_the_accounts_ledger_over_its_window(self):
        said, reader = self.copy()
        reviews = self.store.ledger("reviews")["lines"]
        self.assertEqual(sorted(reviews), ["gh-9301", "gh-9302", "gh-9303", "gh-9304"], "the bot's Reviews comments; a person's is no line")
        accounts = self.store.ledger("accounts")["lines"]
        self.assertEqual(sorted(accounts), ["gh-9402", "gh-9403"], "the window's plain lines; the old one and the duplicate note are not")
        self.assertTrue(accounts["gh-9403"]["body"].startswith("account 1 usage"))
        self.assertIn("Reviews ledger in the store", said)
        self.assertIn("Accounts ledger in the store", said)
        self.assertEqual(self.store.ledger("accounts")["checks"][-1]["watermark"], 9403)
        self.assertEqual(reader.warnings, [])

    def test_the_next_accounts_copy_reads_since_the_last_complete_copy(self):
        self.copy()
        reads = []
        real = self.gh.comments
        self.gh.comments = lambda owner, name, number, since=None: reads.append((number, since)) or real(owner, name, number, since=since)
        self.copy()
        (since,) = [after for number, after in reads if number == 25]
        self.assertEqual(since, "2026-11-27T19:45:00Z", "ten minutes before the store's last complete copy, not the whole window")
        check = self.store.ledger("accounts")["checks"][-1]
        self.assertEqual((check["missing"], check["watermark"]), (0, 9403), "nothing new: the watermark stays")

    def test_each_ledgers_failure_is_its_own(self):
        def reviews_down(request, max_bytes=None, timeout=None):
            if json.loads(request.data).get("ledger") == "reviews":
                return 503, {}
            return self.store.answer(request, max_bytes, timeout)

        said, reader = self.copy(answer=reviews_down)
        self.assertIn("Reviews ledger: not copied", said)
        self.assertTrue(self.store.lines and self.store.ledger("accounts")["lines"], "Runs and Accounts copied all the same")
        self.assertTrue(any("Reviews ledger was not copied" in w for w in reader.warnings))


class TheRest(Base):
    """Slice 3: every other ledger, copied since its last complete copy from
    only the issues updated since then; the registry's titles and months the
    modules' own."""

    def setUp(self):
        super().setUp()
        cost = "<!-- agent-plan-cost run={run} at=20261127T190000Z outcome=ok seconds=1.0 calls=1 rest=1 graphql=0 github_s=0.0 -->"
        self.gh.state_issue("Plan cost", 26, [ledger_comment(cost.format(run=1), 9501, 26, at=fg.ago(hours=3)),
                                              ledger_comment(cost.format(run=2), 9502, 26, at=fg.ago(hours=1))])
        for issue in self.gh.control_issues:
            if issue["number"] == 26:
                issue["updated_at"] = fg.ago(hours=1)

    def test_the_registry_is_the_modules_own(self):
        from agentlib import (actrequests, adminrequests, choices, comparison, defects, quicktrial, schedroute, secaccept, stall, experiments, ghostmessages, ghosttrials, ghspend, ghosttickets, grants, keeper, leadtickets, plancost,
                              schedevents, sizecheck, trackeritems, trackers, triage, unstick)
        own = {"plan_cost": (plancost.PLAN_COST_TITLE, None), "waits": (markers.WAITS_TITLE, None), "schedule_events": (schedevents.TITLE, schedevents.MONTHS),
               "lead": (leadtickets.TITLE, leadtickets.MONTHS), "tracker": (trackeritems.TITLE, trackeritems.MONTHS), "choices": (choices.TITLE, choices.MONTHS),
               "triage": (triage.TITLE, triage.MONTHS), "lanes": (triage.LANES_TITLE, triage.MONTHS), "split": (sizecheck.TITLE, sizecheck.MONTHS),
               "keeper": (keeper.TITLE, keeper.MONTHS), "unstick": (unstick.TITLE, unstick.MONTHS), "grants": (grants.TITLE, grants.MONTHS),
               "ghost_tickets": (ghosttickets.TITLE, ghosttickets.MONTHS), "messages": (ghostmessages.TITLE, ghostmessages.MONTHS),
               "admin_proposals": (adminrequests.TITLE, adminrequests.MONTHS), "acts": (actrequests.TITLE, actrequests.MONTHS),
               "experiments": (experiments.TITLE, experiments.MONTHS), "quick_trial": (quicktrial.TITLE, quicktrial.MONTHS), "stalls": (stall.TITLE, stall.MONTHS),
               "security_accepted": (secaccept.TITLE, secaccept.MONTHS), "planted_defects": (defects.TITLE, None), "findings": (schedroute.FINDINGS_TITLE, schedroute.FINDINGS_MONTHS),
               "model_trials": (comparison.TITLE, comparison.MONTHS), "github_spend": (ghspend.TITLE, ghspend.MONTHS), "trials": (ghosttrials.TITLE, ghosttrials.MONTHS),
               **{source.kind: (source.title, trackers.MONTHS) for source in trackers.SOURCES}}
        for name, (title, months) in own.items():
            self.assertEqual(ledgerstore.REGISTRY[name][0], title, name)
            self.assertEqual(ledgerstore.name_of(title), name)
            if months is not None:
                self.assertEqual(ledgerstore.REGISTRY[name][1], months, name)

    def test_backfilled_then_only_the_issues_updated_since(self):
        said, reader = self.copy()
        self.assertEqual(sorted(self.store.ledger("plan_cost")["lines"]), ["gh-9501", "gh-9502"], "the first run: its months")
        self.assertIn("Plan cost ledger in the store", said)
        reads = []
        real = self.gh.comments
        self.gh.comments = lambda owner, name, number, since=None: reads.append((number, since)) or real(owner, name, number, since=since)
        self.store.at = "2026-11-27T19:59:00Z"
        said, reader = self.copy()
        self.assertNotIn(26, [n for n, _ in reads], "nothing written on it since the last copy: not read at all")
        self.assertGreaterEqual(reader.skipped, 1)
        self.assertIn("other ledger(s) match their mirrors, nothing new", said)


class NotReached(Base):
    def test_a_store_that_cannot_be_reached_is_a_warning_and_no_comparison(self):
        self.store.down = True
        said, reader = self.copy()
        self.assertIn("not copied", said)
        self.assertEqual(self.store.checks, [])
        self.assertTrue(any("not copied into the session store" in w for w in reader.warnings))

    def test_an_older_broker(self):
        said, reader = self.copy(answer=lambda request, max_bytes=None, timeout=None: (404, {}))
        self.assertIn("older than this workflow", said)

    def test_a_mirror_that_cannot_be_read_is_not_a_mismatch(self):
        self.copy()
        reader = self.reader()
        with mock.patch.object(self.gh, "comments", side_effect=GitHubError(502, "GET", "/x", "bad gateway")):
            said, reader = self.copy(reader)
        self.assertIn("could not be read", said)
        self.assertEqual(len(self.store.checks), 1, "nothing compared against an empty mirror")


class RunsIt(Base):
    def test_the_run_copies_after_it_covers_and_says_so(self):
        with open(os.path.join(ROOT, "scripts", "session_tick.py"), encoding="utf-8") as handle:
            text = handle.read()
        run = text.split("\ndef run(", 1)[1].split("\ndef ", 1)[0]
        self.assertLess(run.index("cover(reader"), run.index("copy_ledger_or_warn(reader, broker)\n    for warning"),
                        "the copy reads what cover read; its warnings are printed with the rest")
        self.assertIn("{copied}", run)

    def run_with(self, ticks, said, backfill=False):
        cfg, gh = fg.cfg(), fg.FakeGitHub()
        gh.add_repo(fg.CONTROL)
        with mock.patch.object(session_tick.config, "load", return_value=cfg), \
                mock.patch.object(session_tick.runtime, "env", return_value="http://broker:8080"), \
                mock.patch.object(session_tick.runtime, "require_control_repo"), \
                mock.patch.object(session_tick.runtime, "github_from_env", return_value=gh), \
                mock.patch.object(session_tick.runtime, "summary"), \
                mock.patch.object(session_tick, "pending", return_value=(ticks, said)), \
                mock.patch.object(session_tick.Reader, "use_store", return_value="19 of 19 ledgers store-first") as use, \
                mock.patch.object(session_tick, "copy_ledger_or_warn", return_value="Runs ledger: 3 new lines.") as copy:
            words = session_tick.run(backfill)
        return words, use, copy

    def test_with_no_tick_to_cover_the_ledgers_are_still_copied(self):
        # 2026-12-19 18:10-20:53 UTC: every tick ran out of time, kept no file and was passed over; the copy was
        # never taken, so Plan read every ledger whole from GitHub, and ran out of time again.
        words, use, copy = self.run_with([], ["Tick 50535911528 kept nothing for the session store: passed over."])
        copy.assert_called_once()
        use.assert_called_once()
        self.assertIn("passed over", words)
        self.assertIn("Runs ledger: 3 new lines.", words)

    def test_a_backfill_with_no_tick_copies_from_github_whole(self):
        words, use, copy = self.run_with([], [], backfill=True)
        copy.assert_called_once()
        use.assert_not_called()
        self.assertEqual(words, "Runs ledger: 3 new lines.")


class ApprovalsAsked(Base):
    """Each approval asked of GitHub at a whole copy, for the forge's merge check (session_tick.check_approvals)."""

    def setUp(self):
        super().setUp()
        self.said = [dict(fg.ledger("app", 7, "a" * 40, verdict, "low", run=4242), id=600 + n) for n, verdict in enumerate(("approve", "request_changes", "approve"))]
        for comment in self.said:
            comment.update(node_id=f"IC_{comment['id']}", issue_url="/issues/4")
        self.mirror = ledgerstore.mirror_lines(self.said, {4: "Reviews 2026-11"})
        self.revoked = []

    def ask(self, answer=None):
        def answers(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/ledger/revoke"):
                self.revoked.append(json.loads(request.data)["key"])
                return 200, {"schema": 1, "result": "revoked"}
            return self.store.answer(request)
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer or answers), mock.patch.object(session_tick.runtime, "run_id", return_value=999101):
            return session_tick.check_approvals(self.reader(), BROKER, self.mirror, self.said)

    def held(self) -> list:
        return list(self.store.ledger(ledgerstore.CHECKED_LEDGER)["lines"].values())

    def test_each_approval_gets_its_answer_once(self):
        self.gh.edited_nodes = ("IC_602",)
        self.assertIn("2 approval(s) asked of GitHub: 1 ever edited, 2 answer(s) new", self.ask())
        self.assertEqual(ledgerstore.checked(self.held()), {"600": ledgerstore.digest(self.said[0]["body"])}, "the edited one counts for nothing")
        self.assertEqual(self.revoked, ["gh-602"], "and has ended in the store too")
        document = {"schema": 1, "ledger": ledgerstore.CHECKED_LEDGER, "writer": {"workflow": "sessions-tick.yml", "run": 999101},
                    "lines": [{k: v for k, v in line.items() if k not in ("seq", "writer")} for line in self.held()]}
        self.assertEqual([line.get("error") for line in store_module.check_ledger_lines(document)["lines"]], [None, None], "the store takes them")
        # Again, one edited since its answer: asked again, and taken back.
        self.gh.edited_nodes = ("IC_600",)
        self.assertIn("1 ever edited, 0 answer(s) new", self.ask())
        self.assertEqual(self.revoked[-1], "gh-600")

    def test_the_forge_fetches_the_answers_with_the_reviews_ledger_and_github_does_not(self):
        self.ask()
        now = fg.NOW
        for place, wanted in (("forge", {str(n): ledgerstore.digest(self.said[n - 600]["body"]) for n in (600, 602)}), ("", None)):
            parts = {"reviews": {}}
            with self.subTest(place=place), mock.patch.object(session_tick.brokerclient, "on_forge", return_value=bool(place)), \
                    mock.patch.object(session_tick.ledgers_fetch, "fetch_ledger", side_effect=lambda broker, name, *_: {"lines": self.held()} if name == ledgerstore.CHECKED_LEDGER else {}):
                session_tick.ledgers_fetch.attach_checked(BROKER, parts, now)
                self.assertEqual(parts["reviews"].get("checked"), wanted)
        with mock.patch.object(session_tick.brokerclient, "on_forge", return_value=True), mock.patch("builtins.print"), \
                mock.patch.object(session_tick.ledgers_fetch, "fetch_ledger", side_effect=session_tick.ledgers_fetch.NotDone("503")):
            self.assertIn("not fetched", session_tick.ledgers_fetch.attach_checked(BROKER, parts := {"reviews": {}}, now))
            self.assertNotIn("checked", parts["reviews"], "and then none of them counts")

    def test_a_ledger_that_is_githubs_alone_is_never_whole(self):
        for asked in (True, False):
            reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False, asked)
            self.copy(reader)
            self.assertEqual({title for title, why in reader.unlike.items() if "still GitHub's alone" in why}, set(ledgerstore.LEDGERS.values()) if asked else set())

    def test_without_githubs_answer_or_the_stores_the_copy_is_not_whole(self):
        self.gh.fail["edited_comments"] = GitHubError(502, "POST", "graphql", "no")
        self.assertRaisesRegex(session_tick.NotSent, "GitHub did not say", self.ask)
        self.assertEqual(self.held(), [])
        self.gh.fail.clear()
        self.assertRaises(session_tick.NotSent, self.ask, lambda *a, **k: (503, {}))
        self.said[0]["node_id"] = None
        self.assertRaisesRegex(session_tick.NotSent, "no id to ask", self.ask)


class AWholeCopyAskedFor(unittest.TestCase):
    """docs/sessions.md, "One whole copy, when asked": the engine moves only after a green one."""

    def reader(self, **unlike):
        return mock.Mock(forge=False, unlike=unlike)

    def test_it_says_whole_only_when_no_ledger_is_unlike(self):
        self.assertIn("WHOLE COPY: all ", session_tick.whole_said(self.reader()))
        with self.assertRaisesRegex(session_tick.NotSent, "NOT WHOLE: Grants: not copied; Reviews: 1 not kept"):
            session_tick.whole_said(self.reader(Reviews="1 not kept", Grants="not copied"))

    def test_the_run_fails_only_when_a_whole_copy_was_asked_for(self):
        away = session_tick.NotSent("away")
        for asked, wrong, words, code in (("true", away, "", 1), ("true", None, "WHOLE COPY: all 30 ledgers match", 0), ("true", None, "no broker, so nothing goes", 1),
                                          ("true", session_tick.runtime.Stop(), "", 1), ("false", away, "", 0), ("", away, "", 0), ("", None, "copied", 0)):
            with self.subTest(asked=asked, wrong=wrong, words=words), \
                    mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="", asked=asked: asked if name == "SESSIONS_WHOLE" else default), \
                    mock.patch.object(session_tick, "run", side_effect=wrong, return_value=words) as run, \
                    mock.patch("builtins.print"):
                self.assertEqual(session_tick.main([]), code)
                self.assertEqual(run.call_args.args, (False, None, asked == "true"))

    def test_it_starts_only_with_enough_calls_left(self):
        gh = fg.FakeGitHub()
        gh.add_repo(fg.CONTROL)
        for left, starts in (({}, False), ({"core": {"remaining": 999}}, False), ({"core": {"remaining": 1000}}, True)):
            gh.rate = left
            with self.subTest(left=left), mock.patch.object(session_tick.config, "load", return_value=fg.cfg()), \
                    mock.patch.object(session_tick.runtime, "env", return_value="http://broker:8080"), \
                    mock.patch.object(session_tick.runtime, "require_control_repo"), mock.patch.object(session_tick.runtime, "summary"), \
                    mock.patch.object(session_tick.runtime, "github_from_env", return_value=gh), \
                    mock.patch.object(session_tick, "pending", return_value=([], [])), \
                    mock.patch.object(session_tick, "copy_ledger_or_warn", return_value="copied.") as copied:
                if starts:
                    self.assertIn("WHOLE COPY: all ", session_tick.run(False, None, True))
                else:
                    self.assertRaisesRegex(session_tick.NotSent, "NOT WHOLE: GitHub leaves", session_tick.run, False, None, True)
                self.assertEqual(copied.called, starts)

    def test_each_way_a_copy_can_fail_is_kept(self):
        for wrong in (session_tick.NotSent("503"), None):
            reader = mock.Mock(warnings=[], unlike={}, quiet=[], skipped=0)
            with mock.patch.object(session_tick.brokerclient, "on_forge", return_value=False), \
                    mock.patch.object(session_tick, "copy_ledger", side_effect=wrong, return_value="done"), \
                    mock.patch.object(session_tick, "cut_refused", side_effect=wrong), mock.patch.object(session_tick, "copy_runs", return_value=""):
                session_tick.copy_ledger_or_warn(reader, "http://broker:8080")
            self.assertEqual(set(reader.unlike), set(ledgerstore.LEDGERS.values()) | {"Lines the store refuses"} if wrong else set())


if __name__ == "__main__":
    unittest.main()
