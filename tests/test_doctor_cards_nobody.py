"""The shift doctor's `cards_waiting_on_nobody` check (docs/shift-doctor.md;
EXAMPLE-911): the status feed's cards that have waited on nobody for more than
an hour, counted and named, from the Status issue and the doctor's own
record of when it first saw each so."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, schedules

TAKEN = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def item(issue, hours, repo="app"):
    return {"repo": repo, "issue": issue, "title": f"Card {issue}", "url": f"https://github.com/acme/{repo}/issues/{issue}", "class": "other",
            "words": "waiting", "first_seen": iso(TAKEN - timedelta(hours=hours))}


def check(items, unread=""):
    return doctor.check_cards_waiting_on_nobody({"taken_at": iso(TAKEN), "cards_unowned": {"items": items, "unread": unread}})


class CardsWaitingOnNobody(unittest.TestCase):
    def test_cards_over_an_hour_are_counted_and_named(self):
        (finding,) = check([item(12, 3), item(13, 0.5), item(14, 1.5, repo="web")])
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action), ("cards_waiting_on_nobody",) * 2 + ("slow", "none"))
        self.assertEqual(finding.title, "2 cards wait on nobody")
        self.assertIn("app#12, web#14", finding.summary)
        self.assertNotIn("app#13", finding.summary, "under an hour: not yet")
        self.assertEqual(finding.facts, {"cards": ["app#12", "web#14"]})
        self.assertTrue(any("app#12" in line and "3 h" in line for line in finding.evidence))

    def test_none_over_an_hour_says_nothing(self):
        self.assertEqual(check([item(12, 0.9)]), [])
        self.assertEqual(check([]), [])
        self.assertEqual(doctor.check_cards_waiting_on_nobody({"taken_at": iso(TAKEN)}), [])

    def test_a_feed_it_could_not_read_is_said(self):
        (finding,) = check([], unread="the Status issue could not be read")
        self.assertEqual((finding.key, finding.severity), ("cards_waiting_on_nobody:unread", "info"))

    def test_it_is_a_check_a_schedule_may_list(self):
        self.assertIn("cards_waiting_on_nobody", schedules.DOCTOR_CHECKS)
        self.assertIn(("cards_waiting_on_nobody", doctor.check_cards_waiting_on_nobody), doctor.CHECKS)


def status_issue(waiting, needs=()):
    feed = {"schema": 1, "generated_at": iso(TAKEN), "waiting": list(waiting), "needs_person": list(needs)}
    return {"number": 5, "title": "Status", "user": {"login": "github-actions[bot]"}, "body": "Status\n\n```json\n" + json.dumps(feed) + "\n```\n"}


class TheCollector(unittest.TestCase):
    def collect(self, issue, seen=None):
        gh = mock.Mock()
        gh.paginate.return_value = [{"title": "Runs 2026-12", "user": {"login": "github-actions[bot]"}, "body": ""}] + ([issue] if issue else [])
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents", cards_seen=seen)
        out = collector.cards_unowned()
        self.assertEqual(gh.paginate.call_args[0], ("repos/acme/agents/issues", {"labels": "agent-state", "state": "all", "per_page": 100}))
        return collector, out

    def test_it_reads_the_cards_that_wait_on_nobody_and_keeps_when_each_was_first_seen(self):
        waiting = [{"repo": "app", "issue": 12, "lane": "waiting", "kind": "experiment", "why": "scored first", "title": "Try it"},
                   {"repo": "app", "issue": 13, "lane": "waiting", "kind": "queued", "why": "ready; no free work slot (2 of 2)"},
                   {"repo": "app", "issue": 14, "lane": "waiting", "held": {"class": "other", "words": "waiting", "who": "nobody"}},
                   {"repo": "app", "issue": 15, "lane": None, "kind": "ignored"}]
        needs = [{"repo": "app", "issue": 20, "lane": "needs_you", "kind": "stuck"}]
        earlier = iso(TAKEN - timedelta(hours=2))
        collector, out = self.collect(status_issue(waiting, needs), seen={"app#12": earlier, "app#99": earlier})
        self.assertEqual([(i["repo"], i["issue"], i["class"], i["first_seen"]) for i in out["items"]],
                         [("app", 12, "other", earlier), ("app", 14, "other", iso(TAKEN))])
        self.assertEqual(collector.cards_seen, {"app#12": earlier, "app#14": iso(TAKEN)}, "a card no longer unowned is forgotten")
        (finding,) = doctor.check_cards_waiting_on_nobody({"taken_at": iso(TAKEN), "cards_unowned": out})
        self.assertEqual(finding.facts, {"cards": ["app#12"]})

    def test_no_issue_or_no_feed_is_unread_never_a_crash(self):
        self.assertEqual(self.collect(None)[1], {}, "no Status issue yet: nothing to check")
        gh = mock.Mock()
        gh.paginate.side_effect = doctor_steps.GitHubError(502, "GET", "x", "bad gateway")
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents")
        self.assertEqual(collector.cards_unowned()["unread"], "the Status issue could not be read")
        self.assertTrue(any("the Status issue" in line for line in collector.problems))
        bad = {"number": 5, "title": "Status", "user": {"login": "github-actions[bot]"}, "body": "no feed here"}
        self.assertTrue(self.collect(bad)[1]["unread"].startswith("the Status issue holds no feed"))
        self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).cards_unowned(), {})


if __name__ == "__main__":
    unittest.main()
