"""A second fetch of the ledgers in one job goes on from its first (scripts/ledgers_fetch.py `_since`): what it leaves is what a
fetch from the start would have left, whatever happened to the ledger in between."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import re
import sys
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import ledgers_fetch  # noqa: E402
from agentlib import ledgerdirect, ledgerread, ledgersource, ledgerstore, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
RUN = "4242"


class Store:
    """The session store's reads of its ledgers: lines numbered as they come, given in that order, a page at a time."""

    def __init__(self):
        self.lines, self.sources, self.revokes, self.asked, self.seq, self.older = {}, {}, {}, [], 0, False

    def keep(self, ledger, key, at=NOW, seq=None, **more):
        self.seq = seq or self.seq + 1
        self.lines.setdefault(ledger, []).append({"seq": self.seq, "key": key, "at": markers.iso(at), "month": markers.iso(at)[:7], "body": key, "author": ACTIONS_BOT,
                                                 "comment_id": int(key[3:]) if key.startswith("gh-") else ledgerstore.DIRECT_ID_BASE + self.seq, **more})

    def answer(self, request, max_bytes=None, timeout=None):
        ask = json.loads(request.data)
        if not request.full_url.endswith("/v1/sessions/ledger/read"):
            return 200, {"schema": 1, "repo": ask.get("repo"), "runs": [], "jobs": {}, "next": 0, "more": False}
        self.asked.append(ask)
        # ledgers_fetch asks for several ledgers at once: what one answer leaves out stays in this call, never in self.
        name, kept = ask["ledger"], self.lines.get(ask["ledger"], [])
        if self.older and {"quiet", "tickets", "left"} & set(ask):
            return 400, {"error": "bad_request"}
        def ticket(line):
            said = dict(re.findall(r" ([a-z]+)=(\S+)", line["body"].split("\n")[0]))
            return f"{said['repo']}#{said['issue']}" if said.get("repo") and said.get("issue", "0") != "0" else None
        if "quiet" in ask or "tickets" in ask:
            keeps = lambda line: any(line["body"].startswith(f"<!-- {marker} ") for marker in ask.get("keep", []))
            alive = {ticket(line) for line in kept if line["at"] >= ask.get("quiet", "")}
            if "left" in ask:
                left = {}
                for line in kept:
                    if ticket(line) and ticket(line) not in alive and not keeps(line):
                        left.setdefault(ticket(line), set()).update(int(n) for n in re.findall(r" pr=([0-9]+)", line["body"]))
                return 200, {"schema": 1, "ledger": name, "lines": [], "left": {t: sorted(pulls) for t, pulls in left.items()}}
            kept = [line for line in kept if (ticket(line) in ask["tickets"] if "tickets" in ask else
                                              ticket(line) is None or ticket(line) in alive or keeps(line))]
        mine = sorted((line for line in kept if line["seq"] > ask["after"] and line["month"] in ask["months"]
                       and line["at"] >= ask.get("since", "") and (ask.get("direct") == "include" or not line["key"].startswith("st-"))), key=lambda line: line["seq"])
        given = mine[:ask["limit"]]
        copied = [int(line["key"][3:]) for line in kept if line["key"].startswith("gh-")]
        sources = self.sources.get(name)
        return 200, {"schema": 1, "lines": given, "next": given[-1]["seq"] if given else ask["after"], "more": len(mine) > len(given),
                     "check": {"complete": {"at": markers.iso(NOW), "watermark": max(copied, default=0), "months": ask["months"]}},
                     **({"sources": sources, "revokes": self.revokes.get(name, [])} if sources else {})}


class Since(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.first = os.path.join(self.temp, "ledgers.json")
        for n in range(1, 5001):
            self.store.keep("runs", f"gh-{n}", NOW - timedelta(hours=2))
        for n in range(6001, 6101):
            self.store.keep("reviews", f"gh-{n}", NOW - timedelta(hours=2))
        self.store.keep("accounts", "gh-7001", NOW - timedelta(hours=2))

    def fetch(self, path, job, now=NOW, base="", sha=None, run=RUN, only="runs,reviews,accounts", **more):
        env = {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "acme/control", "GITHUB_RUN_ID": run, "GITHUB_JOB": job, "LEDGERS_BASE": base, "LEDGERS_BASE_SHA256": sha or "", **more}
        out, printed, self.store.asked = {}, io.StringIO(), []
        with mock.patch.object(ledgers_fetch.config, "load", return_value=mock.Mock(accounts_source="broker", org="acme", control_repo="control")), \
                mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": env.get(name, default)), \
                mock.patch.object(ledgers_fetch.runtime, "now", return_value=now), mock.patch.object(ledgers_fetch.runtime, "set_output", side_effect=out.__setitem__), \
                mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=self.store.answer), contextlib.redirect_stdout(printed):
            self.assertEqual(ledgers_fetch.main(["fetch", path, "--only", only]), 0)
        self.said, self.out = printed.getvalue(), out
        with open(path, encoding="ascii") as handle:
            return json.load(handle)["ledgers"], out["out_sha256"]

    def both(self, now=NOW, **given):
        """The second fetch, begun from the first and from the start: the same file. What the first way asked for."""
        after, _sha = self.fetch(os.path.join(self.temp, "second.json"), "ledgers_publish", now, self.first, given.pop("sha", self.sha), **given)
        asked, said = self.store.asked, self.said
        whole, _sha = self.fetch(os.path.join(self.temp, "whole.json"), "ledgers_publish", now)
        self.assertEqual(after, whole)
        self.said = said
        return {name: [ask["after"] for ask in asked if ask["ledger"] == name] for name in ("runs", "reviews", "accounts")}

    def begin(self):
        _parts, self.sha = self.fetch(self.first, "ledgers")

    # ---- the second fetch at GitHub, whose job may take no artifact: told by numbers, put together by the job that has both files

    def told(self, now=NOW, first=None, **changed):
        """The second fetch from what the first said of itself, as `finish` then reads the two files: ({ledger: its part}, what was asked for)."""
        place = os.path.join(self.temp, "both")
        os.makedirs(os.path.join(place, "first"), exist_ok=True)
        given = {"LEDGERS_NEWEST": self.newest, "LEDGERS_FIRST_SHA256": self.sha, **changed}
        path = os.path.join(place, "ledgers.json")
        self.fetch(path, "ledgers_publish", now, **given)
        asked = {name: [ask["after"] for ask in self.store.asked if ask["ledger"] == name] for name in ("runs", "reviews", "accounts")}
        shutil.copy(self.first, os.path.join(place, "first", "ledgers.json"))
        if first is not None:
            with open(os.path.join(place, "first", "ledgers.json"), "wb") as handle:
                handle.write(first)
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            parts = ledgerread.load_file(path, run=int(RUN), job="ledgers_publish")
        self.printed = printed.getvalue()
        return parts, asked

    def whole(self, now=NOW):
        path = os.path.join(self.temp, "whole.json")
        self.fetch(path, "ledgers_publish", now)
        return ledgerread.load_file(path, run=int(RUN), job="ledgers_publish")

    def start(self, now=NOW):
        _parts, self.sha = self.fetch(self.first, "ledgers", now)
        self.newest = self.out["newest"]

    def test_told_by_numbers_alone_the_two_files_are_the_whole(self):
        self.start()
        self.assertLess(len(self.newest), 4096, "a job output, and one word of the next job's environment")
        self.assertNotIn("gh-", self.newest, "numbers and hashes, nothing a ledger says")
        self.store.keep("runs", "gh-8001")
        self.store.keep("reviews", "gh-8002")
        parts, asked = self.told()
        self.assertEqual(asked["runs"], [3000, 4000, 5000], "from 2,000 numbers before the newest there was")
        self.assertEqual(asked["accounts"], [0], "a window of days moves: from the start")
        self.assertEqual(parts, self.whole())
        self.assertNotIn("newest", self.told() and self.out, "a second fetch's file is no first one's")

    def test_told_of_a_line_written_late_of_direct_lines_and_of_lines_taken_back(self):
        self.store.sources["runs"] = [{"source": "github", "from": None, "to": markers.iso(NOW)}, {"source": "dual", "from": markers.iso(NOW), "to": None}]
        self.store.keep("runs", "st-" + "a" * 32, NOW + timedelta(minutes=1), direct=True)
        self.store.seq += 1
        late = self.store.seq
        self.store.keep("runs", "gh-8001", NOW + timedelta(minutes=1))
        now = NOW + timedelta(minutes=5)
        self.start(now)
        self.store.keep("runs", "gh-8000", NOW + timedelta(minutes=1), seq=late)
        self.store.keep("runs", "st-" + "c" * 32, NOW + timedelta(minutes=6), direct=True)
        self.store.lines["runs"].sort(key=lambda line: line["seq"])
        self.store.revokes["runs"] = [{"key": "gh-7", "by": "founder", "at": markers.iso(NOW)}]
        parts, asked = self.told(now + timedelta(minutes=9))
        self.assertNotIn(0, asked["runs"])
        self.assertEqual(parts, self.whole(now + timedelta(minutes=9)))

    def test_told_of_a_ledger_that_is_another_now_it_is_read_from_the_start(self):
        self.start()
        self.assertEqual(self.told(datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc))[1]["runs"][-6:][0], 0, "another month")
        self.store.sources["runs"] = [{"source": "github", "from": None, "to": markers.iso(NOW)}, {"source": "dual", "from": markers.iso(NOW), "to": None}]
        parts, asked = self.told(NOW + timedelta(minutes=5))
        self.assertIn(0, asked["runs"], "it moved")
        self.assertEqual(parts, self.whole(NOW + timedelta(minutes=5)))

    def test_what_the_first_fetch_said_is_held_to_its_shape(self):
        self.start()
        for bad in ({"LEDGERS_NEWEST": ""}, {"LEDGERS_NEWEST": "["}, {"LEDGERS_NEWEST": '{"ledgers":{"runs":{"to":"9","direct":false,"of":""}},"runs":[]}'}, {"LEDGERS_NEWEST": '{"ledgers":[],"runs":[]}'},
                    {"LEDGERS_FIRST_SHA256": ""}, {"LEDGERS_FIRST_SHA256": "x" * 64}):
            parts, asked = self.told(**bad)
            self.assertEqual((asked["runs"][0], parts), (0, self.whole()), bad)

    def test_part_of_a_ledger_is_never_taken_for_all_of_it(self):
        """Without the first file, or with another, the ledgers that go on from it are missing, as if they had not been fetched."""
        self.start()
        self.store.keep("runs", "gh-8001")
        with open(self.first, "rb") as handle:
            kept = json.load(handle)
        for first in (b"", b"{}", json.dumps(kept).encode() + b" ", json.dumps({**kept, "run": 4243}).encode()):
            self.assertEqual(sorted(self.told(first=first)[0]), ["accounts"], first[:20])
            self.assertIn("Runs, Reviews" if "Runs, Reviews" in self.printed else "Reviews, Runs", self.printed)
        for change in ({"run": 4243}, {"job": "tests"}, {"schema": 1}, {"ledgers": []}, {"first": {"sha256": "0" * 64, "job": "ledgers"}}):
            first = json.dumps({**kept, **change}).encode()
            self.assertEqual(sorted(self.told(first=first, LEDGERS_FIRST_SHA256=hashlib.sha256(first).hexdigest())[0]), ["accounts"], f"its hash fits, {change}")
        # A line the first file has and the store gives no more: not the same ledger.
        self.store.lines["runs"] = [line for line in self.store.lines["runs"] if line["key"] != "gh-4990"]
        self.assertEqual(sorted(self.told()[0]), ["accounts", "reviews"])

    def test_the_first_file_is_the_one_its_own_job_announced(self):
        self.start()
        place = os.path.join(self.temp, "both", "ledgers.json")
        self.told()
        for announced, fits in ((self.sha, True), ("0" * 64, False)):
            with mock.patch.dict(os.environ, {"LEDGERS_FIRST_SHA256": announced}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual("runs" in ledgerread.load_file(place), fits)

    def test_the_runs_of_both_files_are_kept(self):
        records = {n: {"id": n, "status": "completed", "path": ".github/workflows/work.yml", "created_at": markers.iso(NOW)} for n in (71, 72, 73)}
        ended, real, asked = {71}, self.store.answer, []

        def answer(request, max_bytes=None, timeout=None):
            if not request.full_url.endswith("/v1/sessions/runs/read"):
                return real(request, max_bytes, timeout)
            asked.append(json.loads(request.data)["ids"])
            return 200, {"schema": 1, "repo": "control", "runs": [records[n] for n in asked[-1] if n in ended], "jobs": {}, "next": 0, "more": False}
        self.store.answer = answer
        self.store.keep("runs", "gh-8001", body="<!-- agent-run kind=start repo=app issue=7 run=71 -->")
        self.store.keep("runs", "gh-8002", body="<!-- agent-run kind=start repo=app issue=8 run=72 -->")
        for n in range(9001, 12001):
            self.store.keep("runs", f"gh-{n}")
        self.start()
        self.assertEqual(json.loads(self.newest)["runs"], [72], "one that had not ended")
        ended |= {72, 73}
        self.store.keep("runs", "gh-12001", body="<!-- agent-run kind=start repo=app issue=9 run=73 -->")
        self.told()
        self.assertEqual(asked[-1], [72, 73], "71 is in the first file")
        self.assertEqual(sorted(n for _repo, n in ledgerread.runs_of(os.path.join(self.temp, "both", "ledgers.json"), int(RUN), "ledgers_publish")[0]), [71, 72, 73])

    def test_only_the_lines_since_are_asked_for_and_the_file_is_the_whole(self):
        self.begin()
        self.store.keep("runs", "gh-8001")
        self.store.keep("reviews", "gh-8002")
        asked = self.both()
        self.assertEqual(asked["runs"], [3000, 4000, 5000], "from 2,000 numbers before the newest it had")
        self.assertEqual(asked["accounts"], [0], "a window of days moves: from the start")
        self.assertIn("The Runs ledger goes on from this run's first copy: 2001 of its lines asked for again or new.", self.said)
        self.assertNotIn("The Accounts ledger goes on", self.said)

    def test_the_tracker_ledger_is_fetched_for_its_last_31_days(self):
        begins = NOW - timedelta(days=31)
        for n, at in enumerate((begins - timedelta(hours=2), begins - timedelta(minutes=59), begins - timedelta(minutes=57), begins, NOW), 1):
            for name in ("tracker", "unstick"):
                self.store.keep(name, f"gh-{n}", at)
        parts, _sha = self.fetch(self.first, "ledgers", only="tracker,unstick")
        asked = {ask["ledger"]: ask.get("since") for ask in self.store.asked}
        self.assertEqual(asked, {"tracker": markers.iso(begins - timedelta(hours=1)), "unstick": None, "ledger_refused": None})
        self.assertEqual(parts["tracker"]["since"], markers.iso(begins), "an hour more is asked for than the part says it holds")
        self.assertEqual([[line["comment_id"] for line in parts[name]["lines"]] for name in ("tracker", "unstick")], [[2, 3, 4, 5], [1, 2, 3, 4, 5]])
        found, info = ledgerread.read(parts["tracker"], [], lambda *_: [], NOW, 10, ledger="tracker")
        self.assertEqual([c["id"] for c in found], [4, 5], info)
        self.assertGreater(ledgerstore.WINDOW_EDGE.total_seconds(), ledgersource.UNANSWERED_SECONDS)

    def test_a_text_that_is_in_the_file_twice_is_written_once(self):
        text = "<!-- agent-run kind=start repo=app -->\n" + "a long text " * 40
        twin, other = ledgerdirect.direct_key(8001), "st-" + "b" * 32
        self.store.sources["reviews"] = [{"source": "github", "from": None, "to": markers.iso(NOW - timedelta(days=2))}, {"source": "dual", "from": markers.iso(NOW - timedelta(days=2)), "to": None}]
        self.store.keep("reviews", "gh-8001")
        self.store.keep("reviews", twin, direct=True)
        self.store.keep("reviews", other, direct=True)
        for line in self.store.lines["reviews"][-3:]:
            line["body"] = text
        whole = copy.deepcopy(self.store.lines["reviews"][-3:])
        parts, _sha = self.fetch(self.first, "ledgers", only="reviews")
        mine, theirs, free = parts["reviews"]["lines"][-3:]
        self.assertEqual((mine["body"], theirs.get("body"), theirs["same_as"], free["body"]), (text, None, 8001, text), "only the comment's own twin")
        self.assertEqual(ledgerread.load_file(self.first)["reviews"]["lines"][-3:], whole)
        with mock.patch.object(ledgers_fetch.runtime, "env", side_effect={"LEDGERS_BASE": self.first, "LEDGERS_BASE_SHA256": _sha, "GITHUB_RUN_ID": RUN}.get):
            self.assertEqual(ledgers_fetch._base()["reviews"]["lines"][-3:], whole, "and gone on from as they were")
        # Its comment not there, or of other words: never a line without a text, nor with another's.
        parts["reviews"]["lines"].remove(mine)
        found, info = ledgerread.read(ledgersource.unfold(parts["reviews"]), [], lambda *_: [], NOW, 10, ledger="reviews")
        self.assertEqual((found, info["why_code"]), (None, "bad_line"))
        whole[1]["body"] = "other words"
        self.assertEqual(ledgersource.folded({"lines": whole})["lines"], whole)

    def test_a_line_that_was_not_done_being_written_at_the_first_fetch_is_not_missed(self):
        self.store.seq += 1
        late = self.store.seq
        self.store.keep("runs", "gh-8001")
        self.begin()
        self.store.keep("runs", "gh-8000", seq=late)
        self.store.lines["runs"].sort(key=lambda line: line["seq"])
        self.both()

    def test_a_ledger_that_moved_or_whose_lines_were_taken_back_since(self):
        spans = [{"source": "github", "from": None, "to": markers.iso(NOW)}, {"source": "dual", "from": markers.iso(NOW), "to": None}]
        self.store.keep("runs", "st-" + "a" * 32, NOW - timedelta(days=5), direct=True)
        self.begin()
        self.store.sources["runs"] = spans
        self.store.keep("runs", "st-" + "b" * 32, NOW + timedelta(minutes=3), direct=True)
        self.assertEqual(self.both(NOW + timedelta(minutes=5))["runs"][-6:][0], 0, "moved since: all of it, with its direct lines")
        self.fetch(self.first, "ledgers", NOW + timedelta(minutes=5))
        _parts, self.sha = self.fetch(self.first, "ledgers", NOW + timedelta(minutes=5))
        self.store.keep("runs", "st-" + "c" * 32, NOW + timedelta(minutes=6), direct=True)
        self.store.revokes["runs"] = [{"key": "gh-7", "by": "founder", "at": markers.iso(NOW)}]
        asked = self.both(NOW + timedelta(minutes=9))
        self.assertNotIn(0, asked["runs"], "moved before: its direct lines come with those since, and the lines taken back are the newest")

    def test_another_month_is_fetched_from_the_start(self):
        self.begin()
        self.assertEqual(self.both(datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc))["runs"][0], 0)

    def test_a_ledger_that_lost_a_line_is_fetched_from_the_start(self):
        self.begin()
        self.store.lines["runs"] = [line for line in self.store.lines["runs"] if line["key"] != "gh-4990"]
        self.assertIn(0, self.both()["runs"])

    def test_the_stand_in_answers_two_ledgers_at_once(self):
        """2026-12-26: a line run was red with no accounts in the file. While the stand-in answered one ask that leaves lines
        out, it held only that ledger, and the ask for another beside it came back empty."""
        inside, go, real = threading.Event(), threading.Event(), markers.iso
        month = real(NOW)[:7]                               # before the patch: only the answer itself may wait

        def ask(ledger, **more):
            return self.store.answer(mock.Mock(full_url="http://broker:8080/v1/sessions/ledger/read", data=json.dumps(
                {"ledger": ledger, "after": 0, "limit": 500, "months": [month], **more}).encode()))[1]

        def slow(at):
            if threading.current_thread() is not threading.main_thread():
                inside.set()
                go.wait(30)
            return real(at)
        got = []
        with mock.patch.object(markers, "iso", side_effect=slow):
            beside = threading.Thread(target=lambda: got.append(ask("runs", quiet=real(NOW - timedelta(days=1)))))
            beside.start()
            try:
                self.assertTrue(inside.wait(30))
                self.assertEqual([line["key"] for line in ask("accounts")["lines"]], ["gh-7001"])
            finally:
                go.set()
                beside.join()
        self.assertEqual(len(got[0]["lines"]), 500)

    def test_only_this_runs_own_first_file_with_its_announced_hash_is_taken(self):
        self.begin()
        self.assertIn(0, self.both(sha="0" * 64)["runs"])
        self.assertIn("not the one its job announced", self.said)
        self.assertEqual(self.both(sha="")["runs"][0], 0)
        with open(self.first, encoding="ascii") as handle:
            kept = json.load(handle)
        for change in ({"run": 4243}, {"job": "tests"}, {"schema": 1}, {"ledgers": []}, {"ledgers": {"runs": dict(kept["ledgers"]["runs"], lines=[{"seq": "9", "key": "gh-1"}])}}):
            text = json.dumps({**kept, **change}).encode()
            with open(self.first, "wb") as handle:
                handle.write(text)
            self.assertEqual(self.both(sha=hashlib.sha256(text).hexdigest())["runs"][0], 0, change)
        with open(self.first, "wb") as handle:
            handle.write(b"[")
        self.assertEqual(self.both(sha=hashlib.sha256(b"[").hexdigest())["runs"][0], 0)

    def test_the_store_never_changes_or_removes_a_kept_line(self):
        """What `_since` rests on. A change of that has to come here first."""
        read = 0
        for folder, _folders, names in os.walk(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sessions")):
            for name in names:
                if name.endswith((".py", ".sql")) and not name.startswith("test_"):
                    with open(os.path.join(folder, name), encoding="utf-8") as handle:
                        text = handle.read()
                    read += "ledger_line" in text
                    self.assertIsNone(re.search(r"(?i)\b(update\s+ledger_line\s+set|delete\s+from\s+ledger_line\b)", text), name)
        self.assertGreater(read, 2, "the store's code and its migrations")
        self.assertTrue(set(ledgerstore.WINDOWED), "and a windowed ledger is never gone on from")


if __name__ == "__main__":
    unittest.main()
