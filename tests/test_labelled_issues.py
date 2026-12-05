"""Every read the engine must not miss sees an issue GitHub's REST list
leaves out (agentlib/runtime.py `labelled_issues`).

On 2026-12-02 the REST list hid new issues for hours. A job's digest for
the day was one of them, so the job looked unrun and ran four times
(Competitor watch, 8:26 to 8:55 Pacific). The helper adds what GitHub's
GraphQL list has with the label and the REST list does not, read by its
number, newest first; without GraphQL, the REST list alone."""

from __future__ import annotations

import inspect
import unittest

import fake_github as fx
from fake_github import FakeGitHub

from agentlib import planner, runtime

import schedule as schedule_script  # scripts/schedule.py


class Hiding(FakeGitHub):
    """The REST list leaves out the issues in `hidden`; GraphQL lists them all."""

    def __init__(self):
        super().__init__()
        self.hidden = set()
        self.reads = []

    def issues(self, owner, name, labels=None, state="open", since=None):
        return [i for i in super().issues(owner, name, labels, state, since) if i.get("number") not in self.hidden]

    def labelled_issue_numbers_graphql(self, owner, name, label, state="all"):
        pool = self.control_issues if name == fx.CONTROL else self.items.get(name, [])
        return [(i["number"], i.get("created_at") or "", i.get("state") or "open") for i in pool
                if (label is None or label in {l["name"] for l in i.get("labels") or []}) and (state == "all" or (i.get("state") or "open") == state)]

    def issue(self, owner, name, number):
        self.reads.append(number)
        for item in self.control_issues if name == fx.CONTROL else self.items.get(name, []):
            if item["number"] == number:
                return dict(item)
        return super().issue(owner, name, number)


class Helper(unittest.TestCase):
    def test_a_hidden_issue_is_added_newest_first(self):
        gh = Hiding()
        gh.digest(70, "competitor-watch", created=fx.ago(hours=5))
        gh.digest(71, "competitor-watch", created=fx.ago(minutes=10))
        gh.hidden.add(71)
        found = runtime.labelled_issues(gh, "acme", fx.CONTROL, "schedule:competitor-watch", "all")
        self.assertEqual([i["number"] for i in found], [71, 70])
        self.assertEqual(gh.reads, [71], "only the hidden one is read by its number")

    def test_since_keeps_out_what_graphql_adds_from_before(self):
        gh = Hiding()
        gh.digest(60, "competitor-watch", created=fx.ago(days=5))
        gh.hidden.add(60)
        self.assertEqual(runtime.labelled_issues(gh, "acme", fx.CONTROL, "schedule:competitor-watch", "all", fx.ago(days=1)), [])

    def test_without_graphql_the_rest_list_alone(self):
        gh = FakeGitHub()
        gh.digest(70, "competitor-watch")
        self.assertEqual([i["number"] for i in runtime.labelled_issues(gh, "acme", fx.CONTROL, "schedule:competitor-watch", "all")], [70])


class TheJobKnowsItRanToday(unittest.TestCase):
    def test_its_newest_digest_is_found_while_the_list_hides_it(self):
        gh = Hiding()
        gh.digest(70, "competitor-watch", created=fx.ago(days=1))
        gh.digest(71, "competitor-watch", created=fx.ago(minutes=10))
        gh.hidden.add(71)
        job = type("S", (), {"id": "competitor-watch"})()
        self.assertEqual(schedule_script.newest_digest(fx.cfg(), gh, job)["number"], 71)


class EveryReadUsesIt(unittest.TestCase):
    """The reads the audit listed go through the helper, not the REST list."""

    def test_the_reads(self):
        for owner, name in ((schedule_script, "newest_digest"), (planner._Planner, "filed_tickets"), (planner._Planner, "recent_digests")):
            with self.subTest(name=name):
                source = inspect.getsource(getattr(owner, name))
                self.assertIn("labelled_issues(", source)
                self.assertNotIn(".issues(", source.replace("labelled_issues(", ""))
        whole = inspect.getsource(schedule_script)
        self.assertNotIn("gh.issues(", whole, "every issue list in schedule.py goes through the helper")
        import doctor as doctor_script
        self.assertIn("runtime.labelled_issues(gh, org, control, state_label", inspect.getsource(doctor_script.find_issue))


if __name__ == "__main__":
    unittest.main()
