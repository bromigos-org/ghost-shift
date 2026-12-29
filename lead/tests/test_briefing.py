"""The founder's morning brief, posted by the lead each day (lead/scheduling.py, `MorningBrief`;
docs/lead.md, "The morning brief").

The stand-in store refuses what the real one refuses: it holds every body to
the store's own `check_brief` (sessions/sessions.py) and answers a key, a day
and a missing founder the way `Store.post_brief` does (sessions.py, "the
founder's brief": `duplicate` for the same body under its key, `409
conflict` for another body under it, `409 already_posted` for a second brief
the same day, `409 no_recipient` without `brief_to`, `409 recipient_changed`
for a key or day kept for a founder no longer named, `409 brief_expired` for
the key of a brief the clock deleted). The real store itself, with the
founder's inbox and those two refusals, is
sessions/tests/test_lead_morning_brief.py."""

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
SESSIONS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions")


def _store_module():
    """The session store's module, for its own `check_brief`. The store and
    the lead each have a `keeping.py`: the store's is imported for the store
    alone, and the lead's (imported or not) is left as it was."""
    lead_keeping = sys.modules.pop("keeping", None)
    sys.path.insert(0, SESSIONS)
    try:
        import sessions
    finally:
        sys.path.remove(SESSIONS)
        sys.modules.pop("keeping", None)
        if lead_keeping is not None:
            sys.modules["keeping"] = lead_keeping
    return sessions


S = _store_module()
import lead  # noqa: E402
import scheduling as briefing  # noqa: E402  (the morning brief lives with the lead's other jobs)
import test_lead as T  # noqa: E402

ZONE = "America/Los_Angeles"
TICK = "https://github.com/example-org/agents/actions/runs/20123456789"


def at(text: str) -> float:
    """A UTC time as the clock gives it."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def feed(generated="2026-12-18T15:20:00Z", stale="2026-12-18T16:50:00Z", **today) -> dict:
    """A status feed as the tick writes it (docs/status-feed.md): the day's
    counts from the Runs and Reviews ledgers, the lanes, the headline."""
    counts = {"started": 9, "merged": 4, "stuck": 1, "blocked": 0, "rejected": 2}
    counts.update(today)
    return {"schema": 1, "business": "example-co", "timezone": ZONE, "generated_at": generated, "stale_after": stale, "tick_url": TICK,
            "headline": "2 need you · 3 working · 1 waiting · 4 merged today", "repos": ["app"],
            "lanes": [{"id": "needs_you", "title": "Needs you", "count": 2, "others": 0}, {"id": "working", "title": "Working", "count": 3}],
            "counts": {"today": counts, "seven_days": {"started": 50, "merged": 30, "stuck": 3, "blocked": 1, "rejected": 7}}}


class MorningBrief(T.Base):
    def setUp(self):
        super().setUp()
        self.feed = feed()
        self.feed_reads = 0
        self.brief_to = "uid-owner-0001"
        self.store_down = 0              # answer 503 this many times
        self.lose_answer = 0             # keep the brief, then fail the answer this many times
        self.keys, self.days, self.kept = {}, {}, []   # key -> (digest, founder), day -> founder, the briefs kept
        self.expired, self.pages = set(), set()         # keys whose brief the clock deleted; the company's pages
        self.lead_token = "w" * 40       # the store's token for this company's lead writer
        self.answers_next = []           # (status, code) the store gives instead, in turn
        self.store = T.Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        self.now = at("2026-12-18T15:40:00Z")      # 07:40 in Los Angeles
        self.brief = self.lead.morning_brief
        self.brief.clock = lambda: self.now

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            if method != "GET":
                return 405, b'{"error":"method not allowed"}', "application/json"
            if self.broker.seen[-1]["authorization"] != "Bearer " + T.BROKER_TOKEN:
                return 403, b'{"error":"forbidden"}', "application/json"
            self.feed_reads += 1
            # Feeds.document (broker/broker.py:11011) omits a business
            # when its mirror has no feed.
            entries = [] if self.feed is None else [
                {"business": "example-co", "received_at": self.feed["generated_at"], "feed": self.feed}
            ]
            return 200, json.dumps({"schema": 1, "feeds": entries}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def answer_store(self, method, path, body):
        def refuse(status, code):
            return status, json.dumps({"error": {"code": code, "message": code}}).encode(), "application/json"

        # As the store's writers' port (sessions/sessions.py WriterHandler.handle): an unknown route is 404, another
        # verb 405 (WRITER_ROUTES: "/v1/briefs" is POST), a body past its limit 413 (WRITER_BODY_LIMITS,
        # MAX_BRIEF_BODY_BYTES), and a token that is not the company's lead writer's 403 (the route is the "lead"
        # profile's alone). The store has no other limit on how often or for which day: one brief a day
        # (`already_posted`, below) is its only one (Store.post_brief), and check_brief takes any real date.
        if path != "/v1/briefs":
            return refuse(404, "not_found")
        if method != "POST":
            return refuse(405, "not_allowed")
        if len(body) > S.MAX_BRIEF_BODY_BYTES:
            return refuse(413, "too_large")
        if self.store.seen[-1]["authorization"] != "Bearer " + self.lead_token:
            return refuse(403, "forbidden")
        if self.answers_next:
            # What the store's port answered in the case under test (one of the codes above).
            return refuse(*self.answers_next.pop(0))
        if self.store_down:
            self.store_down -= 1
            return refuse(503, "unavailable")
        try:
            checked = S.check_brief(json.loads(body))
        except ValueError:
            checked = None
        if checked is None:
            return refuse(400, "bad_request")
        # As Store.post_brief (sessions/sessions.py), in its order: no founder; then the key, against every key ever
        # posted (founder_brief_key): kept for a founder no longer named `recipient_changed`, another body under it
        # `conflict`, its brief deleted by the clock `brief_expired`, else `duplicate`; then the day: kept for a
        # founder no longer named `recipient_changed`, else `already_posted`; then a page link this company does not
        # have `unknown_page`.
        if not self.brief_to:
            return refuse(409, "no_recipient")
        digest = hashlib.sha256(json.dumps({k: checked[k] for k in ("day", "title", "counts", "links", "lines")}, sort_keys=True).encode()).hexdigest()
        if checked["key"] in self.keys:
            kept_digest, recipient = self.keys[checked["key"]]
            if recipient != self.brief_to:
                return refuse(409, "recipient_changed")
            if kept_digest != digest:
                return refuse(409, "conflict")
            if checked["key"] in self.expired:
                return refuse(409, "brief_expired")
            return 200, json.dumps({"schema": 1, "status": "duplicate", "brief_id": "brf_" + checked["key"]}).encode(), "application/json"
        if checked["day"] in self.days:
            if self.days[checked["day"]] != self.brief_to:
                return refuse(409, "recipient_changed")
            return refuse(409, "already_posted")
        if any(link["kind"] == "page" and link["page_id"] not in self.pages for link in checked["links"]):
            return refuse(409, "unknown_page")
        self.keys[checked["key"]], self.days[checked["day"]] = (digest, self.brief_to), self.brief_to
        self.kept.append(checked)
        if self.lose_answer:
            self.lose_answer -= 1
            return refuse(503, "unavailable")
        return 200, json.dumps({"schema": 1, "status": "posted", "brief_id": "brf_" + checked["key"]}).encode(), "application/json"

    def expire_all(self):
        """The store's clock deletes every kept brief after sensitive_days
        (Clock._expire_messages): the rows and their days go, the keys stay."""
        self.expired |= set(self.keys)
        self.days.clear()
        self.kept.clear()

    def posts(self):
        return [s for s in self.store.seen if s["path"] == "/v1/briefs"]

    # -- the tests ------------------------------------------------------------
    def test_the_lead_runs_the_job_whenever_it_has_a_store(self):
        self.assertTrue(self.brief.enabled)
        self.assertIsInstance(self.brief, briefing.MorningBrief)
        without = self.make(lead.parse_settings(json.dumps(self.settings_dict())))
        self.assertFalse(without.morning_brief.enabled)

    def test_posts_the_days_counts_from_the_ledgers_once_in_the_morning(self):
        # Every count different and none 0, so a count put under another's label, or dropped, shows.
        self.feed = feed(started=13, merged=7, stuck=5, blocked=3, rejected=2)
        self.feed["lanes"][0]["count"] = 11
        self.assertEqual(self.brief.pass_once(), "posted")
        (kept,) = self.kept
        self.assertEqual(kept["day"], "2026-12-18")
        self.assertEqual(kept["key"], briefing.brief_key("example-co", "2026-12-18"))
        # Every count is the feed's own count for today (the Runs and Reviews ledgers'), and the Needs-you lane's,
        # written out here by hand rather than read back from the feed.
        self.assertEqual(kept["counts"], [{"label": "runs started today", "value": 13},
                                          {"label": "merged today", "value": 7},
                                          {"label": "stuck today", "value": 5},
                                          {"label": "blocked today", "value": 3},
                                          {"label": "turned down in review today", "value": 2},
                                          {"label": "need you now", "value": 11}])
        self.assertEqual(kept["links"], [{"kind": "run", "label": "The tick these counts are from", "url": TICK}])
        self.assertEqual(kept["lines"], [self.feed["headline"]])
        self.assertEqual(self.posts()[0]["authorization"], "Bearer " + "w" * 40)
        # The rest of the day: nothing more is sent, and the feed is not read again.
        reads = self.feed_reads
        for later in ("2026-12-18T18:00:00Z", "2026-12-19T07:59:00Z"):
            self.now = at(later)
            self.assertEqual(self.brief.pass_once(), "done")
        self.assertEqual((len(self.posts()), self.feed_reads), (1, reads))
        # The next morning, the next day's brief.
        self.now = at("2026-12-19T15:35:00Z")
        self.feed = feed("2026-12-19T15:30:00Z", "2026-12-19T17:00:00Z", merged=6)
        self.assertEqual(self.brief.pass_once(), "posted")
        self.assertEqual([k["day"] for k in self.kept], ["2026-12-18", "2026-12-19"])
        self.assertEqual(self.kept[1]["counts"][1], {"label": "merged today", "value": 6})

    def test_nothing_before_the_morning_time(self):
        self.now = at("2026-12-18T15:29:00Z")      # 07:29 in Los Angeles
        self.assertEqual(self.brief.pass_once(), "early")
        self.assertEqual(self.posts(), [])
        self.now = at("2026-12-18T15:30:00Z")
        self.assertEqual(self.brief.pass_once(), "posted")

    def test_waits_for_a_feed_of_today_that_is_not_stale(self):
        # Written yesterday evening (local): its "today" counts are yesterday's.
        self.feed = feed("2026-12-18T07:50:00Z", "2026-12-18T09:20:00Z")
        self.assertEqual(self.brief.pass_once(), "stale_feed")
        # Today's, but past its stale_after.
        self.feed = feed("2026-12-18T08:05:00Z", "2026-12-18T09:35:00Z")
        self.assertEqual(self.brief.pass_once(), "stale_feed")
        self.assertEqual(self.posts(), [])
        self.feed = feed()
        self.assertEqual(self.brief.pass_once(), "posted")

    def test_a_count_the_tick_could_not_read_is_left_out_and_said(self):
        self.feed = feed(merged=None, rejected=None)
        self.assertEqual(self.brief.pass_once(), "posted")
        (kept,) = self.kept
        self.assertNotIn("merged today", [c["label"] for c in kept["counts"]])
        self.assertEqual(kept["lines"][-1], "Not read by the tick, so not counted: merged, rejected.")
        # No count at all: no brief.
        self.now = at("2026-12-19T15:35:00Z")
        self.feed = feed("2026-12-19T15:30:00Z", "2026-12-19T17:00:00Z", started=None, merged=None, stuck=None, blocked=None, rejected=None)
        self.feed["lanes"] = []
        self.assertEqual(self.brief.pass_once(), "no_counts")
        self.assertEqual(len(self.kept), 1)

    def test_an_unreachable_store_is_tried_again_with_the_same_brief(self):
        self.store_down = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.feed = feed(merged=5)                 # a newer tick in between
        self.assertEqual(self.brief.pass_once(), "posted")
        bodies = [json.loads(p["body"]) for p in self.posts()]
        self.assertEqual(bodies[0], bodies[1], "a retry sends the same brief")
        self.assertEqual(len(self.kept), 1)

    def test_a_brief_kept_before_its_answer_was_lost_is_a_duplicate_not_a_second(self):
        self.lose_answer = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.assertEqual(self.brief.pass_once(), "duplicate")
        self.assertEqual(len(self.kept), 1)
        self.assertEqual(self.brief.pass_once(), "done")

    def test_after_a_restart_the_days_brief_is_not_posted_twice(self):
        self.assertEqual(self.brief.pass_once(), "posted")
        again = briefing.MorningBrief(self.lead, lead._open, lambda: "w" * 40, lambda: self.now)
        self.feed = feed(merged=8)                 # other counts: under the same key the store says conflict
        self.assertEqual(again.pass_once(), "conflict")
        self.assertEqual(again.pass_once(), "done")
        self.assertEqual(len(self.kept), 1)

    def test_a_company_with_no_founder_named_is_told_once_a_day(self):
        self.brief_to = ""
        self.assertEqual(self.brief.pass_once(), "no_recipient")
        self.assertEqual(self.brief.pass_once(), "done")
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.kept, [])


    def test_the_brief_is_for_the_businesss_own_day_not_utcs(self):
        """The store takes any real date (check_brief), so the day is the
        lead's to get right: 19:00 in Los Angeles on the 18th is already the
        19th in UTC, and the brief posted then is the 18th's."""
        self.now = at("2026-12-19T03:00:00Z")
        self.feed = feed("2026-12-19T02:50:00Z", "2026-12-19T04:20:00Z")
        self.assertEqual(self.brief.pass_once(), "posted")
        self.assertEqual(self.kept[0]["day"], "2026-12-18")
        # The UTC 19th's evening is still not the 19th's morning in Los Angeles.
        self.now = at("2026-12-19T07:00:00Z")
        self.assertEqual(self.brief.pass_once(), "done")
        self.now = at("2026-12-19T15:31:00Z")
        self.feed = feed("2026-12-19T15:25:00Z", "2026-12-19T16:55:00Z")
        self.assertEqual(self.brief.pass_once(), "posted")
        self.assertEqual([k["day"] for k in self.kept], ["2026-12-18", "2026-12-19"])

    def test_a_token_that_is_not_the_lead_writers_is_refused_and_not_retried_all_day(self):
        self.lead_token = "x" * 40       # the store knows the lead's token as another one
        self.assertEqual(self.brief.pass_once(), "forbidden")
        self.assertEqual(self.brief.pass_once(), "done")
        self.assertEqual((len(self.posts()), self.kept), (1, []))


    def test_a_brief_built_before_an_outage_is_not_sent_once_its_feed_is_stale(self):
        self.store_down = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        # The store is back, but the feed the brief was built from (stale at 16:50Z) is not fresh any more and
        # no newer one came: nothing is sent.
        self.now = at("2026-12-18T17:00:00Z")
        self.assertEqual(self.brief.pass_once(), "stale_feed")
        self.assertEqual(len(self.posts()), 1)
        # A fresh feed: the brief is built from it, under the day's same key, and kept once.
        self.feed = feed("2026-12-18T16:55:00Z", "2026-12-18T18:25:00Z", merged=6)
        self.assertEqual(self.brief.pass_once(), "posted")
        (kept,) = self.kept
        self.assertEqual((kept["key"], kept["counts"][1]), (briefing.brief_key("example-co", "2026-12-18"), {"label": "merged today", "value": 6}))
        self.assertEqual(self.brief.pass_once(), "done")

    def test_retry_waits_when_feed_expires_during_broker_read(self):
        self.store_down = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.now = at("2026-12-18T16:49:59Z")

        read_feed = self.lead.broker.feed

        def slow_read():
            current_feed = read_feed()
            self.now = at("2026-12-18T16:50:01Z")
            return current_feed

        self.lead.broker.feed = slow_read
        result = self.brief.pass_once()
        self.assertEqual((result, len(self.posts()), self.kept), ("stale_feed", 1, []))

    def test_retry_waits_when_broker_has_no_feed_even_with_a_fresh_pending_brief(self):
        self.lose_answer = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.feed = None
        self.assertEqual((self.brief.pass_once(), len(self.posts())), ("no_feed", 1))

        self.feed = feed("2026-12-18T15:35:00Z", "2026-12-18T17:05:00Z", merged=6)
        self.assertEqual(self.brief.pass_once(), "duplicate")
        self.assertEqual(len(self.kept), 1)

    def test_a_retry_after_the_founder_changes_is_recipient_changed_never_duplicate(self):
        """The store kept the brief for the founder named then, the answer was
        lost, and the company names another founder before the retry: the real
        store says `409 recipient_changed` (Store.post_brief), never
        `duplicate`, and the lead settles the day without a second brief."""
        self.lose_answer = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.brief_to = "uid-owner-0002"
        self.assertEqual(self.brief.pass_once(), "recipient_changed")
        self.assertEqual(self.brief.pass_once(), "done")
        self.assertEqual((len(self.posts()), len(self.kept)), (2, 1))

    def test_a_retry_of_a_brief_the_clock_deleted_is_brief_expired_never_duplicate(self):
        """The store kept the brief, the answer was lost, and the clock deleted
        it (sensitive_days) before the retry: the real store remembers the key
        without the brief and says `409 brief_expired` (Store.post_brief), and
        the lead settles the day without keeping it again."""
        self.lose_answer = 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        self.expire_all()
        self.assertEqual(self.brief.pass_once(), "brief_expired")
        self.assertEqual(self.brief.pass_once(), "done")
        self.assertEqual((len(self.posts()), self.kept), (2, []))

    def test_a_feed_without_a_readable_stale_after_is_never_posted_from(self):
        """stale_after is a required field of the feed (docs/status-feed.md):
        a feed that lacks it, or whose value cannot be read, may be any age,
        so nothing is posted from it, first or on a retry."""
        for stale in (None, "soon", "2026-12-18 16:50:00"):
            with self.subTest(stale=stale):
                self.feed = feed()
                if stale is None:
                    del self.feed["stale_after"]
                else:
                    self.feed["stale_after"] = stale
                self.assertEqual(self.brief.pass_once(), "stale_feed")
        self.assertEqual(self.posts(), [])
        # A retry: the first send was not answered, then the feed lost its stale_after.
        self.feed, self.store_down = feed(), 1
        self.assertEqual(self.brief.pass_once(), "failed_503")
        del self.feed["stale_after"]
        self.assertEqual((self.brief.pass_once(), len(self.posts())), ("stale_feed", 1))
        self.feed = feed()
        self.assertEqual(self.brief.pass_once(), "posted")

    def test_a_time_zone_that_cannot_be_resolved_holds_the_brief_never_utc(self):
        """At 14:00 UTC it is past 07:30 in UTC but only 06:00 in Los Angeles:
        a missing or unknown zone must not be read as UTC, or the brief goes
        out early. It waits (`bad_zone`, logged once by `run`) until the feed
        names a real zone."""
        self.now = at("2026-12-18T14:00:00Z")      # 14:00 UTC, 06:00 in Los Angeles
        for zone in (None, "", "Mars/Olympus_Mons", 7):
            with self.subTest(zone=zone):
                self.feed = feed("2026-12-18T13:55:00Z", "2026-12-18T15:25:00Z")
                if zone is None:
                    del self.feed["timezone"]
                else:
                    self.feed["timezone"] = zone
                self.assertEqual(self.brief.pass_once(), "bad_zone")
        self.assertEqual(self.posts(), [])
        self.feed = feed("2026-12-18T13:55:00Z", "2026-12-18T15:25:00Z")
        self.assertEqual(self.brief.pass_once(), "early")
        self.now = at("2026-12-18T15:40:00Z")
        self.feed = feed()
        self.assertEqual(self.brief.pass_once(), "posted")
        self.assertEqual(self.kept[0]["day"], "2026-12-18")

    def test_a_refusal_no_retry_changes_settles_the_day(self):
        for status, code in ((405, "not_allowed"), (413, "too_large"), (404, "not_found")):
            with self.subTest(status=status):
                self.brief.done_day, self.answers_next = "", [(status, code)]
                self.brief.zone_name = ""
                sent = len(self.posts())
                self.assertEqual(self.brief.pass_once(), f"refused_{status}")
                self.assertEqual(self.brief.pass_once(), "done")
                self.assertEqual(len(self.posts()), sent + 1, "not sent again the same day")
        self.assertEqual(self.kept, [])



if __name__ == "__main__":
    unittest.main()
