"""A page job answers within its turns (2 Dec 2026: the Dossier job
oh-my-openagent, on the lab's model, paged a 390,000-character tracker in
24 reads for seven tickets, then kept calling tools, each refused, until its
60 turns ran out, run 46962152715). A job that keeps a page and names its
tickets gets only those items (`trackerread.narrowed`), and the lab's model
is told once, as its own turn, to answer when its reads or turns run out
(`localmodel.FORCE_ANSWER`). No network."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import localmodel, schedules, trackerread

from test_localmodel import Opener, call, say

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def snapshot(more=0):
    items = [{"ref": f"ACME-{n}", "url": f"https://tracker.example/ACME-{n}", "title": f"Item {n}", "state": "Todo", "group": "unstarted",
              "assignees": [], "labels": [], "updated_at": "2026-12-02T10:00:00Z", "text": "x" * 1500} for n in range(700, 760)]
    return {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "bromigos", "web": "", "documents_note": "",
                                                              "documents": [{"title": "Notes", "url": None, "updated_at": None, "text": "y" * 1500,
                                                                             "truncated": False}] * 20,
                                                              "projects": [{"identifier": "ACME", "found": True, "items": items, "more": more}]}]}


class Narrowed(unittest.TestCase):
    def test_only_the_tickets_the_page_names_and_which_are_no_longer_open(self):
        refs = trackerread.named_refs("Look for ACME-740 (claims), ACME-741, ACME-799 and ACME-740 again.")
        self.assertEqual(refs, ["ACME-740", "ACME-741", "ACME-799"])
        cut = trackerread.narrowed(snapshot(), refs)
        (project,) = cut["trackers"][0]["projects"]
        self.assertEqual([i["ref"] for i in project["items"]], ["ACME-740", "ACME-741"])
        self.assertEqual((cut["trackers"][0]["documents"], cut["named"]), ([], {"open": ["ACME-740", "ACME-741"], "not_open": ["ACME-799"]}))
        self.assertLess(len(json.dumps(cut)), len(json.dumps(snapshot())) // 20)
        # When the snapshot did not list every open item, a missing one may be among those not listed.
        self.assertEqual(trackerread.narrowed(snapshot(more=5), refs)["named"], {"open": ["ACME-740", "ACME-741"], "not_listed": ["ACME-799"]})
        self.assertEqual(trackerread.narrowed(snapshot(), []), snapshot(), "naming nothing: the whole snapshot")
        self.assertIsNone(trackerread.narrowed(None, refs))

    def test_the_index_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            said = trackerread.write_into(tmp, trackerread.narrowed(snapshot(), ["ACME-740", "ACME-799"]))
            self.assertIn("Only the 1 open item(s) this job names are here; not among the open items (finished or closed): ACME-799", said)
            with open(os.path.join(tmp, trackerread.FILE)) as handle:
                self.assertEqual(json.load(handle)["named"]["not_open"], ["ACME-799"])

    def test_every_page_job_that_reads_the_tracker_names_its_tickets(self):
        folder = os.path.join(ROOT, "schedules")
        jobs = [schedules.load_one(folder, name[:-3]) for name in sorted(os.listdir(folder)) if name.endswith(".md")]
        # On the lab's model; a frontier model reads the whole tracker (the call's agenda).
        pages = [job for job in jobs if getattr(job, "page", False) and "tracker-read" in job.tools and job.model == "local"]
        if not pages:
            self.skipTest("this copy keeps no page job that reads the tracker")
        for job in pages:
            self.assertTrue(trackerread.named_refs(job.prompt), f"{job.id} keeps a page from the tracker but names no ticket: it would page all of it")
            self.assertEqual(job.control_digests, (job.id,), f"{job.id} reads only its own last notes")


class ForcedAnswer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_job(self, opener, max_turns):
        return localmodel.run("THE BRIEF", self.tmp.name, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="hive",
                              system_prompt="You write a digest.", web=True, search_url="http://search.example:8080", max_turns=max_turns, timeout=600,
                              opener=opener)

    def forced_at(self, opener):
        return [n for n, (_url, body, _h) in enumerate(opener.requests, 1)
                if body and body.get("messages") and body["messages"][-1] == {"role": "user", "content": localmodel.FORCE_ANSWER}]

    def test_two_turns_before_the_last_it_is_told_to_answer_and_does(self):
        opener = Opener([call(("web_search", {"query": "x"}))] * 4 + [say("# Digest\n\n## For the page\n- ACME-740: open.")])
        result = self.run_job(opener, max_turns=6)
        self.assertEqual((result["ok"], result["turns"]), (True, 5))
        chats = [r for r in opener.requests if r[0].endswith("/v1/chat/completions")]
        self.assertEqual([n for n, (_u, body, _h) in enumerate(chats, 1) if body["messages"][-1].get("content") == localmodel.FORCE_ANSWER], [4],
                         "told once, as its own turn, at turn max_turns - 2")
        self.assertTrue(chats[3][1].get("tools"), "the tools stay offered (the lab's model answers empty without them)")

    def test_once_its_reads_are_used_it_is_told_at_once(self):
        many = call(*[("web_search", {"query": f"q{n}"}) for n in range(localmodel.MAX_TOOL_CALLS)])
        opener = Opener([many, say("# Digest")])
        result = self.run_job(opener, max_turns=60)
        self.assertTrue(result["ok"])
        chats = [r for r in opener.requests if r[0].endswith("/v1/chat/completions")]
        self.assertEqual(chats[1][1]["messages"][-1]["content"], localmodel.FORCE_ANSWER)

    def test_a_model_that_still_calls_tools_fails_as_before(self):
        result = self.run_job(Opener([call(("web_search", {"query": "x"}))] * 3), max_turns=3)
        self.assertEqual((result["ok"], result["gateway_status"]), (False, "too_many_turns"))


if __name__ == "__main__":
    unittest.main()


class HandRunAnchor(unittest.TestCase):
    """A hand dispatch of schedule.yml names no `session_anchor`: the prepare
    job finds a page job's or a doctor's own issue, as the planner does
    (planner.schedule_anchor), so the run still gets its session grant."""

    def test_the_jobs_own_issue_under_this_repositorys_number(self):
        from types import SimpleNamespace
        from unittest import mock

        import schedule as schedule_script
        from agentlib.github import GitHubError

        asked = []

        def titled(gh, cfg, title, body, create=True):
            asked.append((title, create))
            return {"number": 42}

        page = SimpleNamespace(name="pipeline", kind="digest", page=True)
        doctor = SimpleNamespace(name="shift-doctor", kind="doctor", page=False)
        digest = SimpleNamespace(name="news", kind="digest", page=False)
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "1475073738"}), mock.patch.object(schedule_script.runtime, "titled_issue", titled):
            self.assertEqual(schedule_script.own_anchor(None, None, page), "github:1475073738#42")
            self.assertEqual(schedule_script.own_anchor(None, None, doctor), "github:1475073738#42")
            self.assertIsNone(schedule_script.own_anchor(None, None, digest), "no page and no doctor: no grant wanted")
        self.assertEqual(asked, [("pipeline", False), ("shift-doctor", False)], "found, never opened here")
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "1475073738"}), \
                mock.patch.object(schedule_script.runtime, "titled_issue", lambda *a, **k: None):
            self.assertIsNone(schedule_script.own_anchor(None, None, page), "before its first run opened the issue")

        def broken(*_a, **_k):
            raise GitHubError(502, "GET", "repos/x", "x")

        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "1475073738"}), mock.patch.object(schedule_script.runtime, "titled_issue", broken):
            self.assertIsNone(schedule_script.own_anchor(None, None, page))
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "x"}), mock.patch.object(schedule_script.runtime, "titled_issue", titled):
            self.assertIsNone(schedule_script.own_anchor(None, None, page))
