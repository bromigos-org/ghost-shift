"""Ledger lines written to the session store directly, the shadow
(docs/sessions.md, "Lines the engine writes here itself"; control#2829):
a comment on a ledger's issue is noted, the job's file keeps the notes of
each step, the send step posts them as direct lines keyed by their comment,
and the session store's run compares them with the comments.

Run: python3 -m unittest discover -s tests -p test_ledger_direct.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import ledgerdirect, ledgerstore  # noqa: E402
from agentlib.github import GitHub  # noqa: E402
import ledgers_direct  # noqa: E402

LINE = "<!-- agent-run kind=start repo=app issue=7 run=4601 -->\napp#7: started"


def written(cid=101, at="2026-12-12T10:00:05Z", body=LINE):
    return {"id": cid, "created_at": at, "body": body, "issue_url": "https://api.github.com/repos/o/agents/issues/40"}


class Notes(unittest.TestCase):
    def setUp(self):
        ledgerdirect.OUTBOX.clear()

    def tearDown(self):
        ledgerdirect.OUTBOX.clear()

    def test_a_ledger_s_issue_and_any_other(self):
        self.assertEqual(ledgerdirect.ledger_of_title("Runs 2026-12"), "runs")
        self.assertEqual(ledgerdirect.ledger_of_title("Plan cost 2026-11"), "plan_cost")
        for other in ("Runs", "Status", "Something 2026-12", "Fix the parser"):
            self.assertIsNone(ledgerdirect.ledger_of_title(other), other)

    def test_a_comment_is_noted_by_its_comment_s_key(self):
        self.assertTrue(ledgerdirect.note("Runs 2026-12", written(), LINE))
        self.assertEqual(ledgerdirect.OUTBOX, [{"ledger": "runs", "key": ledgerdirect.direct_key(101), "month": "2026-12", "body": LINE,
                                                "at": "2026-12-12T10:00:05Z", "comment_id": 101}])
        self.assertRegex(ledgerdirect.direct_key(101), r"\Ast-[0-9a-f]{32}\Z")
        self.assertEqual(ledgerdirect.direct_key(101), ledgerdirect.direct_key(101), "the same comment, the same key")
        self.assertNotEqual(ledgerdirect.direct_key(101), ledgerdirect.direct_key(102))

    def test_what_is_not_a_line_is_not_noted(self):
        for title, answer in (("Status", written()), ("Runs 2026-12", {"id": 0, "created_at": "2026-12-12T10:00:05Z"}),
                              ("Runs 2026-12", {"id": 5, "created_at": "yesterday"}), ("Runs 2026-12", "not a comment"),
                              ("Runs 2026-12", written(body="A duplicate of #12, made while GitHub's issue list lagged. Its lines ..."))):
            with self.subTest(title=title, answer=answer):
                self.assertFalse(ledgerdirect.note(title, answer, LINE))
        self.assertEqual(ledgerdirect.OUTBOX, [])

    def test_the_client_notes_only_comments_on_a_ledger_s_issue(self):
        gh = GitHub.__new__(GitHub)
        answers = iter([written(101), written(102), written(103)])
        gh.request = lambda method, path, body=None, **_: next(answers)
        gh._ledger_titles = {("agents", 40): "Runs 2026-12", ("agents", 41): "Status"}
        gh.comment("o", "agents", 40, LINE)
        gh.comment("o", "agents", 41, LINE)
        gh.comment("o", "app", 40, LINE)
        self.assertEqual([entry["comment_id"] for entry in ledgerdirect.OUTBOX], [101], "the control repository's ledger issue only")

    def test_each_step_adds_to_the_job_s_file(self):
        with tempfile.TemporaryDirectory() as temp:
            environ = {"LEDGER_DIRECT_FILE": "ledger-direct.json", "RUNNER_TEMP": temp}
            path = ledgerdirect.out_path(environ)
            self.assertEqual(path, os.path.join(temp, "ledger-direct.json"))
            ledgerdirect.note("Runs 2026-12", written(101), LINE)
            self.assertEqual(ledgerdirect.save(path), 1)
            ledgerdirect.OUTBOX.clear()
            ledgerdirect.note("Reviews 2026-12", written(102), LINE)
            ledgerdirect.note("Runs 2026-12", written(101), LINE)
            self.assertEqual(ledgerdirect.save(path), 2, "the next step adds its own; a line already there stays once")
            self.assertEqual([(e["ledger"], e["comment_id"]) for e in ledgerdirect.load(path)], [("runs", 101), ("reviews", 102)])
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "lines": [{"ledger": "runs", "key": "st-" + "0" * 32, "month": "2026-12", "body": LINE,
                                                   "at": "2026-12-12T10:00:05Z", "comment_id": 101}]}, handle)
            self.assertEqual(ledgerdirect.load(path), [], "a key that is not its comment's is no note")
        for off in ({}, {"LEDGER_DIRECT_FILE": "x.json"}, {"LEDGER_DIRECT_FILE": "../x.json", "RUNNER_TEMP": "/tmp"}, {"RUNNER_TEMP": "/tmp"}):
            self.assertIsNone(ledgerdirect.out_path(off), off)
        self.assertEqual(ledgerdirect.save(None, [{"ledger": "runs"}]), 0, "nowhere to keep them: nothing")

    def test_the_comparison_with_the_comments(self):
        mirror = ledgerstore.mirror_lines([dict(written(101), user={"login": "github-actions[bot]"}),
                                           dict(written(102), user={"login": "github-actions[bot]"})], {40: "Runs 2026-12"})
        found = ledgerdirect.twins(mirror, {ledgerdirect.direct_key(101): "x", "st-" + "f" * 32: "y"})
        self.assertEqual(found, {"twinned": 1, "orphans": ["st-" + "f" * 32]})


class Send(unittest.TestCase):
    def entries(self):
        ledgerdirect.OUTBOX.clear()
        ledgerdirect.note("Runs 2026-12", written(101), LINE)
        ledgerdirect.note("Runs 2026-12", written(102), LINE + " again")
        ledgerdirect.note("Reviews 2026-12", written(103), LINE)
        out = list(ledgerdirect.OUTBOX)
        ledgerdirect.OUTBOX.clear()
        return out

    def test_each_ledger_s_lines_as_direct_lines(self):
        posts = []

        def poster(broker, body):
            posts.append(body)
            return {"schema": 1, "results": [{"key": line["key"], "result": "kept"} for line in body["lines"]]}
        results = ledgers_direct.send("http://broker:8085", self.entries(), poster=poster)
        self.assertEqual(results, {"reviews": {"kept": 1}, "runs": {"kept": 2}})
        self.assertEqual([p["ledger"] for p in posts], ["reviews", "runs"])
        line = posts[1]["lines"][0]
        self.assertEqual(set(line), {"key", "month", "body", "author", "at"}, "no comment id, no issue, no writer: the broker stamps the writer")
        self.assertEqual((line["key"], line["author"]), (ledgerdirect.direct_key(101), "github-actions[bot]"))
        self.assertEqual(set(posts[0]), {"schema", "ledger", "lines"})
        self.assertIn("runs 2 kept", ledgers_direct.summary(results))

    def test_a_post_that_fails_is_counted_never_raised(self):
        def poster(broker, body):
            raise ledgers_direct.NotSent("the session store, or its writer token, is not there right now")
        results = ledgers_direct.send("http://broker:8085", self.entries(), poster=poster)
        self.assertEqual(results["runs"]["not_sent"], 2)
        self.assertIn("not there", results["runs"]["why"])

    def test_a_refusal_says_why(self):
        def poster(broker, body):
            return {"schema": 1, "results": [{"key": line["key"], "result": "refused", "why": "screened"} for line in body["lines"]]}
        self.assertEqual(ledgers_direct.send("http://broker:8085", self.entries(), poster=poster)["reviews"], {"refused_screened": 1})

    def test_nothing_to_do_without_a_broker(self):
        with tempfile.TemporaryDirectory() as temp:
            old = dict(os.environ)
            try:
                os.environ.pop("AGENT_BROKER_URL", None)
                os.environ.update({"LEDGER_DIRECT_FILE": "ledger-direct.json", "RUNNER_TEMP": temp})
                self.assertEqual(ledgers_direct.main(["send"]), 0)
            finally:
                os.environ.clear()
                os.environ.update(old)
        self.assertEqual(ledgers_direct.main(["other"]), 2)


if __name__ == "__main__":
    unittest.main()
