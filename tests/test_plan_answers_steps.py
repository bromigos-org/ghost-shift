"""The tick's steps for the incremental Plan's answers in the lab
(scripts/plan_answers.py): fetch every page before the plan, keep this
tick's in batches after it and remove the file, never a failed tick."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import plan_answers  # noqa: E402
from agentlib import incremental  # noqa: E402

ANSWER = [{"event": "labeled", "label": {"name": "agent:ready"}}]


BUS_NONE = (200, {"schema": 1, "events": [], "next": 0, "more": False})


def item(number, answer=ANSWER):
    return {"repo": "app", "number": number, "key": "issue_events", "updated_at": "2026-12-14T02:00:00Z",
            "sha256": incremental.digest(answer), "answer": answer}


class Steps(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"AGENTS_PLAN_INCREMENTAL": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_step(self, verb, answer, source="broker", prepare=None):
        cfg = mock.Mock(accounts_source=source, org="acme", control_repo="control", plan_incremental=getattr(self, "how", "on"),
                        shell_sets=getattr(self, "sets", ()))
        sent = []

        def reply(request, max_bytes, timeout):
            body = json.loads(request.data)
            sent.append((request.full_url, body))
            self.assertEqual(max_bytes, plan_answers.MAX_PAGE_BYTES if request.full_url.endswith("/plan-answers/read") else 1024 * 1024)
            return answer(request.full_url, body)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(plan_answers.config, "load", return_value=cfg), \
                mock.patch.object(plan_answers.runtime, "env", side_effect=lambda name, default="": {"AGENT_BROKER_URL": "http://broker:8080",
                                                                                                 "GITHUB_REPOSITORY": "acme/control"}.get(name, default)), \
                mock.patch.object(plan_answers.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(plan_answers.brokerclient, "answer", side_effect=reply), mock.patch("builtins.print") as said:
            path = os.path.join(directory, "plan-answers.json")
            if prepare:
                prepare(path)
            code = plan_answers.main([verb, path])
            left = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    left = json.load(handle)
            self.bus = None
            if os.path.exists(os.path.join(directory, "plan-bus-in.json")):
                with open(os.path.join(directory, "plan-bus-in.json"), encoding="utf-8") as handle:
                    self.bus = json.load(handle)
        return code, sent, left, " ".join(str(c.args[0]) for c in said.call_args_list)

    def test_fetch_reads_every_page_into_one_file(self):
        pages = [(200, {"schema": 1, "answers": [item(1)], "next": 5, "more": True}), (200, {"schema": 1, "answers": [item(2)], "next": 9, "more": False})]
        code, sent, left, words = self.run_step("fetch", lambda url, body: BUS_NONE if "/bus/" in url else pages.pop(0))
        self.assertEqual(code, 0)
        self.assertEqual([(url, body["after"]) for url, body in sent if url.endswith("/read")], [("http://broker:8080/v1/sessions/plan-answers/read", 0),
                                                                                                ("http://broker:8080/v1/sessions/plan-answers/read", 5)])
        self.assertEqual([a["number"] for a in left["answers"]], [1, 2])
        self.assertIn("2 answer(s)", words)

    def store(self, sizes, budget=768 * 1024):
        """A stand-in for the store's read (sessions.py `read_plan_answers`): `limit` + 1 rows read, a page cut at
        `budget` bytes of answers, one larger alone; what it read is counted in self.rows_read."""
        self.rows_read, self.limits = 0, []
        answers = [item(n, [{"body": "x" * size}]) for n, size in enumerate(sizes, 1)]

        def reply(url, body):
            if "/bus/" in url:
                return BUS_NONE
            after, limit = body.get("after", 0), body.get("limit", 500)
            self.limits.append(limit)
            rows = answers[after:after + limit + 1]
            self.rows_read += len(rows)
            out, size, more = [], 0, len(rows) > limit
            for row in rows[:limit]:
                size += len(json.dumps(row["answer"], separators=(",", ":")))
                if out and size > budget:
                    more = True
                    break
                out.append(row)
            return 200, {"schema": 1, "answers": out, "next": after + len(out), "more": more}
        return reply

    def test_a_page_asks_for_about_as_many_as_fit_so_the_store_reads_little_more_than_it_sends(self):
        """2026-12-22: each page asked for 500 when about 30 fitted its 768 KiB, so the store read 501 rows of
        some 25 KB for every 30 it sent; 3,244 answers took 105 pages and 61 to 82 s."""
        sizes = [25_000] * 3244
        code, sent, left, words = self.run_step("fetch", self.store(sizes))
        self.assertEqual(code, 0)
        self.assertEqual([a["number"] for a in left["answers"]], list(range(1, 3245)), "every answer, in order")
        self.assertLess(self.rows_read, 3 * 3244, f"the store read {self.rows_read} rows for 3,244 answers")
        self.assertEqual(self.limits[0], plan_answers.FIRST_LIMIT)
        self.assertTrue(all(plan_answers.LEAST_LIMIT <= n <= plan_answers.MOST_LIMIT for n in self.limits))
        self.assertIn("3244 answer(s)", words)
        self.assertRegex(words, r"\d+ page\(s\) in [0-9.]+ s, [0-9.]+ s of it waiting for identity tokens")

    def test_small_answers_still_come_many_to_a_page(self):
        code, _sent, left, _words = self.run_step("fetch", self.store([300] * 2000))
        self.assertEqual((code, len(left["answers"])), (0, 2000))
        self.assertEqual(self.limits[:4], [64, 128, 256, 500], "full by count: twice as many each time, up to the store's most")
        self.assertLessEqual(len(self.limits), 7)

    def test_one_large_answer_alone_on_its_page_does_not_starve_the_rest(self):
        sizes = [2_000] * 100 + [2_500_000] + [2_000] * 100
        code, _sent, left, _words = self.run_step("fetch", self.store(sizes))
        self.assertEqual((code, [a["number"] for a in left["answers"]]), (0, list(range(1, 202))))
        self.assertTrue(all(n >= plan_answers.LEAST_LIMIT for n in self.limits))

    def test_each_pages_identity_token_is_asked_for_while_the_page_before_is_read(self):
        import threading
        tokens, pages = [], 12

        def token(_broker):
            with asked:
                tokens.append(threading.get_ident())
                asked.notify_all()
                return f"a.b.{len(tokens)}"

        def reply(url, body):
            if "/bus/" in url:
                return BUS_NONE
            after = body["after"]
            # This page isn't answered before the next one's token was asked for: by order, not by the clock, which a busy machine stretches.
            with asked:
                if after + 1 < pages and not late and not asked.wait_for(lambda: len(tokens) >= after + 2, timeout=20):
                    late.append(after + 1)
            return 200, {"schema": 1, "answers": [item(after + 1)], "next": after + 1, "more": after + 1 < pages}

        used, late, asked = [], [], threading.Condition()
        real_post = plan_answers._post

        def post(broker, path, document, most=plan_answers.MAX_ANSWER_BYTES, identity=None):
            if path.endswith("/plan-answers/read"):
                used.append(identity)
            return real_post(broker, path, document, most, identity)

        with mock.patch.object(plan_answers, "_post", post):
            got = None
            with mock.patch.object(plan_answers.brokerclient, "identity_token", side_effect=token), \
                    mock.patch.object(plan_answers.brokerclient, "answer", side_effect=lambda request, max_bytes, timeout: reply(request.full_url, json.loads(request.data))):
                got = plan_answers.read_answers("http://broker:8080")
        answers, why, count, _waited, _seconds = got
        self.assertEqual((why, count, [a["number"] for a in answers]), ("", pages, list(range(1, pages + 1))))
        self.assertEqual(len(set(used)), pages, "a token of its own for each page")
        self.assertEqual(late, [], "pages read to their end before the next one's token was asked for")

    def test_a_token_that_cannot_be_had_ends_the_read_with_what_came(self):
        calls = []

        def token(_broker):
            calls.append(1)
            if len(calls) > 2:
                raise plan_answers.brokerclient.NoToken("no identity token")
            return "a.b.c"

        def reply(request, max_bytes, timeout):
            after = json.loads(request.data)["after"]
            return 200, {"schema": 1, "answers": [item(after + 1)], "next": after + 1, "more": True}
        with mock.patch.object(plan_answers.brokerclient, "identity_token", side_effect=token), \
                mock.patch.object(plan_answers.brokerclient, "answer", side_effect=reply):
            answers, why, pages, _waited, _seconds = plan_answers.read_answers("http://broker:8080")
        self.assertEqual(([a["number"] for a in answers], pages), ([1, 2], 2))
        self.assertIn("no identity token", why)

    def test_a_page_too_large_is_said_and_never_reads_as_no_answers(self):
        refused = (413, {"error": "answer_too_large"})
        pages = [(200, {"schema": 1, "answers": [item(1)], "next": 5, "more": True}), refused]
        code, _sent, left, words = self.run_step("fetch", lambda url, body: BUS_NONE if "/bus/" in url else pages.pop(0))
        self.assertEqual((code, [a["number"] for a in left["answers"]]), (0, [1]), "the pages before it are used")
        self.assertIn("::warning::only 1 of the answers", words)
        self.assertIn("answer_too_large", words)
        code, _sent, left, words = self.run_step("fetch", lambda url, body: BUS_NONE if "/bus/" in url else refused)
        self.assertEqual((code, left), (0, None), "no file, never an empty list")
        self.assertIn("answer_too_large", words)

    def test_a_page_that_does_not_say_it_is_the_last_is_not_taken_for_it(self):
        for why, off in (("no `more`", {"next": 5}), ("null", {"next": 5, "more": None}), ("a cursor that stands still", {"next": 0, "more": True})):
            code, _sent, left, words = self.run_step("fetch", lambda url, body, off=off: BUS_NONE if "/bus/" in url
                                                     else (200, {"schema": 1, "answers": [item(1)], **off}))
            self.assertEqual((code, left), (0, None), why)
            self.assertIn("out of shape", words)
        code, _sent, _left, _words = self.run_step("fetch", lambda url, body: (200, {"schema": 1, "events": [], "next": 0}))
        self.assertIsNone(self.bus, "nor of the bus's events")

    def test_an_answers_file_from_before_is_never_this_ticks(self):
        def before(path):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"answers": [item(9)]}, handle)
            with open(os.path.join(os.path.dirname(path), "plan-bus-in.json"), "w", encoding="utf-8") as handle:
                json.dump({"events": [], "complete": True}, handle)
        code, _sent, left, _words = self.run_step("fetch", lambda url, body: (503, {}), prepare=before)
        self.assertEqual((code, left, self.bus), (0, None, None))
        code, _sent, left, _words = self.run_step("fetch", lambda url, body: BUS_NONE if "/bus/" in url else (413, {"error": "answer_too_large"}), prepare=before)
        self.assertEqual((code, left), (0, None))

    def test_fetch_never_fails_the_tick(self):
        for why, status in (("an older broker", (404, {"error": "not found"})), ("an older store", (502, {"error": "older"})), ("refused", (403, {}))):
            code, _sent, left, words = self.run_step("fetch", lambda url, body, status=status: status)
            self.assertEqual((code, left), (0, None), why)
            self.assertIn("::warning::", words, why)
        code, sent, left, _words = self.run_step("fetch", lambda url, body: (200, {}), source="github-secrets")
        self.assertEqual((code, sent, left), (0, [], None), "no broker, nothing asked")

    def test_nothing_fetched_when_off_and_the_answers_only_in_on(self):
        self.how = "off"
        code, sent, left, words = self.run_step("fetch", lambda url, body: (200, {}))
        self.assertEqual((code, [url.rsplit("/v1/sessions/", 1)[1] for url, _ in sent], left, self.bus), (0, ["bus/lab-pulls"], None, None),
                         "off: the lab PRs alone, and an answer out of shape leaves no file")
        self.assertIn("is off", words)
        code, sent, left, words = self.run_step("fetch", lambda url, body: BUS_NONE)
        self.assertEqual((code, list(self.bus)), (0, ["lab_pulls"]))
        self.assertIn("only the lab PRs fetched", words)
        self.how = "shadow"
        code, sent, left, words = self.run_step("fetch", lambda url, body: BUS_NONE)
        self.assertEqual(([url.rsplit("/v1/sessions/", 1)[1] for url, _ in sent], left), (["bus/pull-requests", "bus/checks", "bus/lab-pulls"], None),
                         "shadow: the bus alone")
        self.assertEqual(self.bus["events"], [])
        self.how = "off"
        with mock.patch.dict(os.environ, {"AGENTS_PLAN_INCREMENTAL": "on"}):
            _code, sent, _left, _words = self.run_step("fetch", lambda url, body: BUS_NONE if "/bus/" in url
                                                       else (200, {"schema": 1, "answers": [], "next": 0, "more": False}))
        self.assertEqual(len(sent), 4, "the variable over business.yml: the bus (its three reads) and the answers")

    def test_the_bus_every_page_from_two_hours_back(self):
        self.how = "shadow"
        event = {"seq": 7, "repo": "app", "number": 12, "type": "pull_request.synchronize", "at": "2026-12-14T10:00:00Z", "head": "agent/issue-3",
                 "state": "open", "merged": False, "sha": "abcdef1"}
        pages = [(200, {"schema": 1, "events": [event], "next": 40, "more": True}), (200, {"schema": 1, "events": [dict(event, seq=41)], "next": 90, "more": False})]
        check = {"seq": 50, "repo": "acme/app", "type": "check_suite.completed", "at": "2026-12-14T10:00:00Z", "sha": "4e5f6a7", "number": 12,
                 "head": "agent/issue-3", "conclusion": "success"}
        code, sent, _left, words = self.run_step("fetch", lambda url, body: (200, {"schema": 1, "events": [check], "next": 50, "more": False})
                                                 if url.endswith("/bus/checks") else BUS_NONE if url.endswith("/bus/lab-pulls") else pages.pop(0))
        self.assertEqual(code, 0)
        self.assertEqual(self.bus["checks"]["events"], [check])
        self.assertTrue(self.bus["checks"]["complete"])
        self.assertIn("1 check event(s)", words)
        self.assertEqual(set(sent[0][1]), {"schema", "since"}, "the first page from a time")
        self.assertEqual(sent[1][1], {"schema": 1, "after": 40}, "then by the cursor")
        self.assertTrue(self.bus["complete"])
        self.assertEqual([e["seq"] for e in self.bus["events"]], [7, 41])
        self.assertIn("2 pull request event(s)", words)

    def test_the_lab_prs_and_an_older_broker_without_them(self):
        self.how = "shadow"
        lab = {"seq": 60, "repo": "acme/app", "number": 4, "type": "review.approved", "at": "2026-12-22T04:00:00Z", "branch": "agent/issue-3",
               "state": "open", "sha": "1c24633", "item": None}
        code, _sent, _left, words = self.run_step("fetch", lambda url, body: (200, {"schema": 1, "events": [lab], "next": 60, "more": False})
                                                  if url.endswith("/bus/lab-pulls") else BUS_NONE)
        self.assertEqual((code, self.bus["lab_pulls"]["events"], self.bus["lab_pulls"]["complete"]), (0, [lab], True))
        self.assertIn("1 lab PR event(s)", words)
        code, _sent, _left, words = self.run_step("fetch", lambda url, body: (404, {}) if url.endswith("/bus/lab-pulls") else BUS_NONE)
        self.assertEqual((code, "lab_pulls" in self.bus, "checks" in self.bus), (0, False, True))
        self.assertIn("no lab PR events", words)

    def test_the_shell_sets_places_come_beside_the_bus_whatever_the_mode_and_only_with_the_sets_listed(self):
        self.sets = ("a set",)
        places = {"schema": 1, "taken_at": "2026-12-22T20:00:00Z", "sets": {"acme-shell": {"max": 3, "used": 1}}}
        kept = {"taken_at": places["taken_at"], "sets": places["sets"]}
        for how, first in (("off", ["lab-pulls"]), ("shadow", ["pull-requests", "checks", "lab-pulls"])):
            self.how = how
            code, sent, _left, words = self.run_step("fetch", lambda url, body: (200, places) if url.endswith("/v1/shell-places") else BUS_NONE)
            self.assertEqual((code, self.bus["shell_places"]), (0, kept), how)
            self.assertEqual([url.rsplit("/", 1)[1] for url, _ in sent], first + ["shell-places"])
            self.assertEqual(sent[-1][1], {"schema": 1}, "the tick names no set and no business")
            self.assertIn("the places of 1 shell set(s)", words)
        # The other reads failed: the places still come. And no places: the rest stands, and the step says so.
        _code, _sent, _left, _words = self.run_step("fetch", lambda url, body: (200, places) if url.endswith("/v1/shell-places") else (502, {"error": "older"}))
        self.assertEqual(self.bus, {"shell_places": kept})
        for refused in ((404, {}), (429, {}), (503, {}), (200, {"schema": 1, "sets": []})):
            code, _sent, _left, words = self.run_step("fetch", lambda url, body, refused=refused: refused if url.endswith("/v1/shell-places") else BUS_NONE)
            self.assertEqual((code, "shell_places" in self.bus, "lab_pulls" in self.bus), (0, False, True), refused)
            self.assertIn("counts from business.yml", words)

    def test_the_lab_prs_still_come_when_the_pull_request_read_fails(self):
        self.how = "shadow"
        lab = {"seq": 60, "repo": "acme/app", "number": 4, "type": "pull_request.opened", "at": "2026-12-22T04:00:00Z", "branch": "agent/issue-3",
               "state": "open", "sha": "1c24633", "item": None, "sender": "ghost"}
        code, _sent, _left, words = self.run_step("fetch", lambda url, body: (200, {"schema": 1, "events": [lab], "next": 60, "more": False})
                                                  if url.endswith("/bus/lab-pulls") else (502, {"error": "older"}))
        self.assertEqual((code, list(self.bus), self.bus["lab_pulls"]["events"]), (0, ["lab_pulls"], [lab]))
        self.assertIn("::warning::", words)
        self.assertIn("1 lab PR event(s)", words)

    def test_an_older_broker_leaves_the_checks_out(self):
        self.how = "shadow"
        code, _sent, _left, words = self.run_step("fetch", lambda url, body: (404, {}) if url.endswith("/bus/checks") else BUS_NONE)
        self.assertEqual((code, self.bus["complete"], "checks" in self.bus), (0, True, False))
        self.assertIn("no check events", words)

    def test_a_bus_cut_short_is_said_and_never_fails(self):
        self.how = "shadow"
        with mock.patch.object(plan_answers, "BUS_PAGES", 2):
            code, _sent, _left, _words = self.run_step("fetch", lambda url, body: (200, {"schema": 1, "events": [], "next": body.get("after", 0) + 1, "more": True}))
        self.assertEqual((code, self.bus["complete"]), (0, False))
        code, _sent, left, words = self.run_step("fetch", lambda url, body: (404, {}))
        self.assertEqual((code, left, self.bus), (0, None, None))
        self.assertIn("::warning::", words)

    def test_keep_sends_batches_and_removes_the_file(self):
        def prepare(path):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"answers": [item(n) for n in range(1, plan_answers.BATCH_ANSWERS + 3)]}, handle)
        code, sent, left, words = self.run_step("keep", lambda url, body: (200, {"schema": 1, "results": [{"result": "kept"}] * len(body["answers"])}),
                                                prepare=prepare)
        self.assertEqual(code, 0)
        self.assertEqual([(url.rsplit("/", 1)[1], len(body["answers"])) for url, body in sent], [("plan-answers", plan_answers.BATCH_ANSWERS), ("plan-answers", 2)])
        self.assertIsNone(left, "the file is removed")
        self.assertIn(f"{plan_answers.BATCH_ANSWERS + 2} answer(s) kept", words)

    def test_keep_removes_the_file_when_the_lab_is_not_there(self):
        def prepare(path):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"answers": [item(1)]}, handle)
        code, _sent, left, words = self.run_step("keep", lambda url, body: (503, {"error": "unavailable"}), prepare=prepare)
        self.assertEqual((code, left), (0, None))
        self.assertIn("::warning::", words)

    def test_batches_hold_to_the_bytes(self):
        big = [item(n, answer=[{"body": "x" * (plan_answers.BATCH_BYTES // 3)}]) for n in range(4)]
        self.assertEqual([len(part) for part in plan_answers.batches(big)], [2, 2])
        self.assertEqual(plan_answers.batches([item(1, answer=[{"body": "x" * (plan_answers.BATCH_BYTES + 1)}])]), [], "one too big is left out")


if __name__ == "__main__":
    unittest.main()
