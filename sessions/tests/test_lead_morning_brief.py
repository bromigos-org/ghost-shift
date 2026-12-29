"""The lead's daily job posts the morning brief, and the founder's inbox
holds it (lead/scheduling.py, `MorningBrief`; docs/lead.md, "The morning brief").

Against the real store: the lead's own pass, with its own request code,
posts through the store's writers' port as the company's lead writer, and
the designated founder reads the brief in their signed-in inbox with the
day's counts exactly as the status feed gave them (the Runs and Reviews
ledgers' counts for today, docs/status-feed.md `counts`). Nothing here
stands in for the store: the request the lead makes is handed to the
store's own handler. Needs a Postgres (SESSIONS_TEST_DSN), like the other
database tests; CI's sessions workflow requires it (SESSIONS_REQUIRE_DB)."""

from __future__ import annotations

import dataclasses
import importlib.util
import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_founder_briefs as FB  # noqa: E402
from test_founder_briefs import S  # noqa: E402
from test_sessions import COFOUNDER, DSN, OWNER  # noqa: E402

# The lead's file, loaded by its path: the lead's folder has a keeping.py of
# its own, which must not take the store's place on the import path.
_SPEC = importlib.util.spec_from_file_location("lead_scheduling", os.path.join(os.path.dirname(os.path.dirname(HERE)), "lead", "scheduling.py"))
briefing = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(briefing)

TICK = "https://github.com/example-org/control/actions/runs/20123456789"


def at(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def feed(day: str, **today) -> dict:
    """The status feed the tick wrote that morning (docs/status-feed.md)."""
    counts = {"started": 11, "merged": 5, "stuck": 1, "blocked": 0, "rejected": 3}
    counts.update(today)
    return {"schema": 1, "business": "bromigos", "timezone": "America/Los_Angeles", "generated_at": f"{day}T15:20:00Z",
            "stale_after": f"{day}T16:50:00Z", "tick_url": TICK, "headline": "2 need you · 4 working · 5 merged today",
            "lanes": [{"id": "needs_you", "title": "Needs you", "count": 2}], "counts": {"today": counts}}


class _Answer:
    def __init__(self, status: int, raw: bytes):
        self.status, self._raw = status, raw

    def read(self, limit: int = -1) -> bytes:
        return self._raw if limit < 0 else self._raw[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LeadPostsTheMorningBrief(FB.BriefCase):
    def opener(self, request, _seconds):
        """The lead's request, handed to the store's own writers' port."""
        headers = {k.lower(): v for k, v in request.header_items()}
        status, answer = self.writer.handle(request.get_method(), urlsplit(request.full_url).path, headers, "192.0.2.1", request.data or b"")[:2]
        raw = json.dumps(answer).encode()
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "refused", {}, io.BytesIO(raw))
        return _Answer(status, raw)

    def job(self, now: str, the_feed: dict):
        lead = SimpleNamespace(settings=SimpleNamespace(sessions_url="http://store.invalid", business="bromigos"),
                               broker=SimpleNamespace(feed=lambda: the_feed), log=SimpleNamespace(say=lambda **_f: None))
        return briefing.MorningBrief(lead, self.opener, lambda: self.tokens["writer_lead_bromigos"], lambda: at(now))

    def inbox(self, sub):
        status, answer = self.as_person("GET", "/v1/t/bromigos/inbox", sub)
        self.assertEqual(status, 200, answer)
        return answer["briefs"]

    def test_the_days_brief_is_in_the_founders_inbox_with_the_ledgers_counts(self):
        the_feed = feed("2026-10-20")
        job = self.job("2026-10-20T15:40:00Z", the_feed)
        self.assertEqual(job.pass_once(), "posted")
        (kept,) = [b for b in self.inbox(OWNER) if b["day"] == "2026-10-20"]
        # The feed's counts for today (11 started, 5 merged, 1 stuck, 0 blocked, 3 turned down) and 2 needing you, written out by hand.
        self.assertEqual({c["label"]: c["value"] for c in kept["counts"]},
                         {"runs started today": 11, "merged today": 5, "stuck today": 1,
                          "blocked today": 0, "turned down in review today": 3, "need you now": 2})
        self.assertEqual(kept["links"], [{"kind": "run", "label": "The tick these counts are from", "url": TICK}])
        self.assertEqual(kept["title"], "Good morning")
        # Only the designated founder: the other owner finds none.
        self.assertEqual([b for b in self.inbox(COFOUNDER) if b["day"] == "2026-10-20"], [])
        # The same day again, and after a restart with newer counts: still the one brief, as first posted.
        self.assertEqual(job.pass_once(), "done")
        self.assertEqual(self.job("2026-10-20T16:00:00Z", feed("2026-10-20", merged=9)).pass_once(), "conflict")
        (still,) = [b for b in self.inbox(OWNER) if b["day"] == "2026-10-20"]
        self.assertEqual(still["counts"], kept["counts"])

    def test_a_brief_the_store_kept_before_its_answer_was_lost_is_not_kept_twice(self):
        job = self.job("2026-10-21T15:40:00Z", feed("2026-10-21"))
        _day, body = briefing.build_brief(feed("2026-10-21"), at("2026-10-21T15:40:00Z"), "bromigos")
        self.assertEqual(self.lead(body)[0], 200)        # kept, as if the lead never heard back
        self.assertEqual(job.pass_once(), "duplicate")
        self.assertEqual(len([b for b in self.inbox(OWNER) if b["day"] == "2026-10-21"]), 1)


    def test_the_store_limits_a_brief_to_one_a_day_and_nothing_else(self):
        """What the lead's tests' stand-in store holds the lead to, shown on
        the real store: it keeps a brief for any real date, even one long
        past (check_brief never compares the day with the clock, so the day
        is the lead's to get right), refuses a second brief for a day that
        has one (`already_posted`, its only limit on how often), and refuses
        a writer that is not the company's lead (403)."""
        _day, old = briefing.build_brief(feed("2026-10-22"), at("2026-10-22T15:40:00Z"), "bromigos")
        old = dict(old, day="2020-01-06", key=FB.key(9101))
        self.assertEqual(self.lead(old)[1]["status"], "posted")
        job = self.job("2026-10-22T15:40:00Z", feed("2026-10-22"))
        another = dict(old, day="2026-10-22", key=FB.key(9102))
        self.assertEqual(self.lead(another)[1]["status"], "posted")
        self.assertEqual(job.pass_once(), "already_posted")
        self.assertEqual(self.lead(dict(another, key=FB.key(9103)))[1]["error"]["code"], "already_posted")
        # Another writer's token: refused, and the lead's job says so and leaves the day.
        other = briefing.MorningBrief(job.lead, self.opener, lambda: self.tokens["writer_broker"], lambda: at("2026-10-23T15:40:00Z"))
        other.lead.broker.feed = lambda: feed("2026-10-23")
        self.assertEqual(other.pass_once(), "forbidden")
        self.assertEqual([b for b in self.inbox(OWNER) if b["day"] == "2026-10-23"], [])


    def test_a_retry_after_the_founder_changes_is_recipient_changed(self):
        """What the stand-in's `recipient_changed` stands for: the store kept
        the brief, the lead never heard back, and the company names another
        founder before the retry. The real store refuses it, never
        `duplicate`, and the new founder's inbox holds nothing of it."""
        the_feed = feed("2026-10-24")
        _day, body = briefing.build_brief(the_feed, at("2026-10-24T15:40:00Z"), "bromigos")
        self.assertEqual(self.lead(body)[1]["status"], "posted")
        self.config.tenants["bromigos"] = dataclasses.replace(self.bromigos, brief_to=COFOUNDER)
        self.addCleanup(self.config.tenants.__setitem__, "bromigos", self.bromigos)
        job = self.job("2026-10-24T15:40:00Z", the_feed)
        self.assertEqual(job.pass_once(), "recipient_changed")
        self.assertEqual(job.pass_once(), "done")
        self.assertEqual([b for b in self.inbox(COFOUNDER) if b["day"] == "2026-10-24"], [])

    def test_a_retry_of_a_brief_the_clock_deleted_is_brief_expired(self):
        """What the stand-in's `brief_expired` stands for: the store kept the
        brief, the lead never heard back, and the clock deleted it after
        sensitive_days. The real store refuses the retry and keeps nothing."""
        the_feed = feed("2026-10-25")
        _day, body = briefing.build_brief(the_feed, at("2026-10-25T15:40:00Z"), "bromigos")
        self.assertEqual(self.lead(body)[1]["status"], "posted")
        later = datetime.now(timezone.utc) + timedelta(days=S.DEFAULT_RETENTION["sensitive_days"] + 1)
        S.Clock(self.store, self.connect, log=lambda **f: None)._expire_messages(self.bromigos, later)
        job = self.job("2026-10-25T15:40:00Z", the_feed)
        self.assertEqual(job.pass_once(), "brief_expired")
        self.assertEqual([b for b in self.inbox(OWNER) if b["day"] == "2026-10-25"], [])


if __name__ == "__main__":
    unittest.main()
