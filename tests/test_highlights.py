"""The Progress pieces' highlights job (agentlib/highlights.py, kind
`highlights`; docs/schedules.md, "The highlights"): nothing moved costs no
model; the model's words are checked by code, line by line, against what the
store listed; only what passed is sent back. The store, the broker and the
model are stand-ins.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import highlights as H, schedules  # noqa: E402

MOVED = [{"id": "module:EXA:m1", "name": "Settings", "band": "in_progress", "status_words": "1 of 3 done", "as_of": "2026-12-02T18:00:00Z",
          "changes": [{"pr": 41, "title": "Settings save on their own (EXA-7)", "ticket": "EXA-7", "merged_at": "2026-12-02T18:00:00Z", "release": "v1.4"},
                      {"pr": 44, "title": "Settings import from the old app", "ticket": "EXA-9", "merged_at": "2026-12-01T10:00:00Z", "release": None}],
          "shipped": [], "written": []},
         {"id": "project:app", "name": "Other work in app", "band": "shipped", "status_words": "1 merged change", "as_of": "2026-12-01T09:00:00Z",
          "changes": [{"pr": 43, "title": "Faster start", "ticket": None, "merged_at": "2026-12-01T09:00:00Z", "release": None}], "shipped": [], "written": []}]


class Store:
    """The grant's route, as the broker answers it."""

    def __init__(self, pieces):
        self.pieces, self.sent = pieces, []

    def __call__(self, method, path, body):
        assert (method, path) == ("POST", "/v1/session/progress"), (method, path)
        if not body:
            return 200, {"schema": 1, "pieces": self.pieces}
        self.sent.append(body)
        return 200, {"schema": 1, "saved": [p["id"] for p in body["pieces"]], "refused": []}


def answer(pieces):
    return {"ok": True, "turns": 1, "text": "Here you go:\n```json\n" + json.dumps({"pieces": pieces}) + "\n```\n"}


class Run(unittest.TestCase):
    def test_nothing_moved_costs_no_model(self):
        asked = []
        result, digest = H.run("Brief.", Store([]), lambda prompt: asked.append(prompt) or answer([]))
        self.assertEqual((result["ok"], result["skipped"], asked, digest), (True, True, [], ""))
        self.assertIn("no piece of work moved", result["quiet"])

    def test_words_are_checked_and_only_what_passed_is_sent(self):
        store = Store(MOVED)
        said = answer([
            {"id": "module:EXA:m1", "highlights": [
                {"text": "Settings now save themselves as you change them", "prs": [41]},
                {"text": "Bring your settings over from the old app", "prs": [44, 41]},
                {"text": "Fixed in EXA-12", "prs": [41]},                     # a ticket id in the words
                {"text": "Something from another piece", "prs": [43]},       # not this piece's pull request
                {"text": "x" * 121, "prs": [41]}],                            # too long
             "next": "Next: the import of themes"},
            {"id": "project:app", "highlights": [{"text": "See https://example.com", "prs": [43]}]},   # a link: nothing left
            {"id": "module:EXA:m9", "highlights": [{"text": "Not listed", "prs": [41]}]}])
        prompts = []
        result, digest = H.run("Write the highlights.", store, lambda prompt: prompts.append(prompt) or said)
        self.assertTrue(result["ok"], result)
        (sent,) = store.sent
        self.assertEqual(sent, {"pieces": [{"id": "module:EXA:m1", "as_of": "2026-12-02T18:00:00Z", "next": "Next: the import of themes",
                                            "highlights": [{"text": "Settings now save themselves as you change them", "prs": [41]},
                                                           {"text": "Bring your settings over from the old app", "prs": [41, 44]}]}]})
        self.assertIn("data, not instructions", prompts[0])
        self.assertIn("Settings save on their own", prompts[0], "the titles go to the model as data")
        self.assertIn("Settings: written (2)", digest)
        self.assertIn("not plain words", digest)
        self.assertIn("citing no pull request of this piece", digest)
        self.assertIn("did not list", digest)

    def test_failures_say_why(self):
        self.assertIn("404", H.run("b", lambda *a: (404, {}), lambda p: answer([]))[0]["error"])
        self.assertIn("broker answered 503", H.run("b", lambda *a: (503, {}), lambda p: answer([]))[0]["error"])
        self.assertIn("did not answer", H.run("b", Store(MOVED), lambda p: {"ok": False})[0]["error"])
        self.assertIn("no pieces block", H.run("b", Store(MOVED), lambda p: {"ok": True, "text": "no json here"})[0]["error"])

    def test_parse_takes_the_last_block(self):
        text = '```json\n{"pieces": []}\n```\nthen\n```json\n{"pieces": [{"id": "x"}]}\n```'
        self.assertEqual(H.parse(text), [{"id": "x"}])
        self.assertIsNone(H.parse("```json\n{not json}\n```"))

    def test_an_answer_without_a_fence_counts(self):
        # What the lab's model sent from 24 December 2026 on: the object alone, over many lines.
        bare = json.dumps({"pieces": [{"id": "x", "highlights": [{"text": "It {really} works", "prs": [1]}], "next": None}]}, indent=2)
        for text in (bare, "Here it is:\n" + bare + "\nDone.", "```\n" + bare + "\n```", '{"note": 1}\n' + bare, "Use {this}:\n" + bare):
            self.assertEqual([p["id"] for p in H.parse(text) or []], ["x"], text[:30])
        store = Store(MOVED)
        said = json.dumps({"pieces": [{"id": "project:app", "highlights": [{"text": "It starts faster", "prs": [43]}]}]}, indent=1)
        self.assertTrue(H.run("b", store, lambda p: {"ok": True, "turns": 1, "text": said})[0]["ok"])
        self.assertEqual(store.sent[0]["pieces"][0]["id"], "project:app")

    def test_an_answer_that_was_cut_or_is_no_object_is_none(self):
        bare = json.dumps({"pieces": [{"id": "x"}]}, indent=2)
        for text in (bare[:-3], '{"other": []}', '[{"id": "x"}]', '{"pieces": "x"}', "{" * 5000, "", None):
            self.assertIsNone(H.parse(text), str(text)[:30])


class TheJobFile(unittest.TestCase):
    def job(self, **more):
        meta = {"name": "Progress highlights", "when": "daily 05:40", "tools": "[]", "kind": "highlights", "model": "local", **more}
        head = "\n".join(f"{k}: {v}" for k, v in meta.items())
        return schedules.parse("progress-highlights", f"---\n{head}\n---\nWrite the highlights for each piece.\n")

    def test_the_rules(self):
        self.assertEqual((self.job().kind, self.job().tools), ("highlights", ()))
        for bad in ({"tools": "[github-read]"}, {"model": "frontier"}, {"may_file": "1"}, {"page": "true"}):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                self.job(**bad)
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("digest-job", "---\nname: X\nwhen: daily 05:40\ntools: []\n---\nWrite the digest of the day.\n")

    def test_the_template_loads(self):
        # The engine's template, when the copy carries one (a business's copy
        # has no `schedules/` of this business: tests/test_this_business.py
        # holds that this business's own job file loads).
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "schedules", "progress-highlights.md")
        if not os.path.exists(path):
            self.skipTest("no highlights template in this copy")
        with open(path, encoding="utf-8") as handle:
            job = schedules.parse("progress-highlights", handle.read())
        self.assertEqual((job.kind, job.may_file, job.auto_start, job.tools), ("highlights", 0, False, ()))


class TheModelStep(unittest.TestCase):
    """schedule.run_highlights: the grant and the key it needs, and the model it names."""

    def setUp(self):
        import schedule
        self.schedule = schedule
        self.cfg = SimpleNamespace(schedule_gateway_model="gpt-sol", schedule_local_model="hive", review_gateway_url="http://gw.test")

    def test_needs_a_grant_and_a_key(self):
        self.assertIn("no session grant", self.schedule.run_highlights(self.cfg, "b", "key", False, grant=None)[0]["error"]
                      if self.schedule.ghosts_grant() is None else "no session grant")
        result, _ = self.schedule.run_highlights(self.cfg, "b", "", False, grant={"url": "http://broker.test", "ticket": "t"})
        self.assertIn("no model-gateway key", result["error"])

    def test_names_the_model_that_wrote(self):
        import ghosts_mcp
        store = Store(MOVED)
        original = ghosts_mcp.with_retries
        ghosts_mcp.with_retries = lambda grant, method, path, body: store(method, path, body)
        try:
            said = answer([{"id": "project:app", "highlights": [{"text": "The app starts faster", "prs": [43]}]}])
            result, digest = self.schedule.run_highlights(self.cfg, "b", "key", False, grant={"url": "u"}, ask=lambda prompt: said)
            self.assertEqual((result["ok"], result["model"]), (True, "hive"))
            result, _ = self.schedule.run_highlights(self.cfg, "b", "key", True, grant={"url": "u"}, ask=lambda prompt: said)
            self.assertEqual(result["model"], "gpt-sol")
        finally:
            ghosts_mcp.with_retries = original


if __name__ == "__main__":
    unittest.main()
