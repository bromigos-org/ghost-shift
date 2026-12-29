"""How long GPT starts pause after the ChatGPT plan refused a run that named
no reset (markers.gpt_refused_since, markers.gpt_pause_until; work.py
`gpt_pause`). On 2026-12-09 the plan refused every GPT run from 23:26Z; each
refusal paused GPT for one hour, so every time the hour lapsed the next tick
started GPT work again (nine runs at once at 08:42Z, all refused). Then the
pause became as long again as the plan has refused every GPT run, at most 12
hours; on 2026-12-10 that guess kept the plan resting to 12:13Z the next day
although its week reset at 00:14Z. Now the guess is short (15 minutes,
doubling to an hour): a plan really out longer says so in its own reading,
which holds GPT to its reset (planner.gpt_room). No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import codex_cli, markers

BOT = "github-actions[bot]"
NOW = datetime(2026, 12, 9, 8, 54, tzinfo=timezone.utc)


def line(body, at, user=BOT):
    return {"body": body, "user": {"login": user}, "created_at": markers.iso(at)}


def refused(at, run, source="work app#7", account=0):
    return line(markers.account_line(account, at, source, run, until=at + timedelta(hours=1)), at)


def spent(at, run, account=0):
    return line(markers.spent_line(account, run, "app", 7, {"input": 1000, "output": 10}, {}), at)


class RefusedSince(unittest.TestCase):
    def test_the_night_of_2026_12_09(self):
        """A GPT run got through at 21:27Z; from 23:26Z the plan refused every one."""
        times = ["2026-12-08T23:26:39Z", "2026-12-09T01:11:44Z", "2026-12-09T03:04:57Z", "2026-12-09T05:28:38Z", "2026-12-09T05:43:10Z"]
        comments = [spent(datetime(2026, 12, 8, 21, 27, tzinfo=timezone.utc), 100)]
        comments += [refused(markers.parse_time(when), 200 + n) for n, when in enumerate(times)]
        since = markers.gpt_refused_since(comments, BOT, NOW)
        self.assertEqual(since, datetime(2026, 12, 8, 23, 26, 39, tzinfo=timezone.utc))
        self.assertEqual(markers.gpt_pause_until(since, NOW) - NOW, markers.GPT_PAUSE_MAX, "9.5 hours refused: the longest guess, an hour")

    def test_a_gpt_run_that_got_through_starts_the_count_again(self):
        comments = [refused(NOW - timedelta(hours=6), 1), spent(NOW - timedelta(hours=3), 2), refused(NOW - timedelta(minutes=5), 3)]
        self.assertEqual(markers.gpt_refused_since(comments, BOT, NOW), NOW - timedelta(minutes=5))

    def test_a_refused_runs_own_spent_line_is_not_a_run_that_got_through(self):
        comments = [refused(NOW - timedelta(hours=4), 1), spent(NOW - timedelta(hours=4), 1), refused(NOW - timedelta(hours=1), 3)]
        self.assertEqual(markers.gpt_refused_since(comments, BOT, NOW), NOW - timedelta(hours=4))

    def test_only_the_plans_work_lines_by_the_workflow_count(self):
        comments = [refused(NOW - timedelta(hours=5), 1, account=2), refused(NOW - timedelta(hours=5), 2, source="schedule morning"),
                    line(markers.account_line(0, NOW - timedelta(hours=5), "work app#7", 3), NOW - timedelta(hours=5), user="someone"),
                    refused(NOW - timedelta(hours=60), 4)]
        self.assertIsNone(markers.gpt_refused_since(comments, BOT, NOW), "other accounts, a schedule, another author, past the horizon")
        self.assertIsNone(markers.gpt_refused_since([], BOT, NOW))


class PauseUntil(unittest.TestCase):
    def test_fifteen_minutes_at_least(self):
        self.assertEqual(markers.gpt_pause_until(None, NOW), NOW + timedelta(minutes=15))
        self.assertEqual(markers.gpt_pause_until(NOW - timedelta(minutes=10), NOW), NOW + timedelta(minutes=15))
        self.assertEqual(markers.gpt_pause_until(NOW + timedelta(minutes=3), NOW), NOW + timedelta(minutes=15), "a line a little ahead of the clock")

    def test_it_doubles_with_each_refused_start_and_stops_at_an_hour(self):
        start, at, pauses = NOW, NOW, []
        for _ in range(6):
            until = markers.gpt_pause_until(start, at)
            pauses.append(until - at)
            at = until
        self.assertEqual(pauses, [timedelta(minutes=m) for m in (15, 15, 30, 60, 60, 60)])
        self.assertEqual(markers.gpt_pause_until(NOW - timedelta(days=2), NOW), NOW + timedelta(hours=1), "never the 12 hours of 2026-12-10")


class NamedReset(unittest.TestCase):
    """A refusal that says when it lifts rests GPT until then (codex_cli.limit_reset)."""

    def at(self, text):
        found = codex_cli.limit_reset(text, NOW.timestamp())
        return None if found is None else datetime.fromtimestamp(found, timezone.utc)

    def test_codexs_own_words(self):
        self.assertEqual(self.at("You've hit your usage limit. Try again at 4:13 PM."), datetime(2026, 12, 9, 16, 13, tzinfo=timezone.utc))
        self.assertEqual(self.at("You've hit your usage limit. Upgrade to Pro, or try again at Dec 11th, 2026 12:14 AM."),
                         datetime(2026, 12, 11, 0, 14, tzinfo=timezone.utc))
        self.assertEqual(self.at("usage limit reached, try again in 2 days 3 hours 5 minutes"), NOW + timedelta(days=2, hours=3, minutes=5))
        self.assertEqual(self.at("429 quota exceeded; resets in 600 seconds"), NOW + timedelta(minutes=10))

    def test_a_per_minute_limit_rests_minutes(self):
        self.assertEqual(self.at("Rate limit reached for gpt-6.2-sol on tokens per min (TPM). Please try again in 1m30s."), NOW + timedelta(seconds=90))
        self.assertEqual(self.at("Rate limit reached: requests per minute"), NOW + timedelta(seconds=codex_cli.PER_MINUTE_REST))

    def test_nothing_named_is_none(self):
        """Run 48672689750 (2026-12-10 23:38Z): the planner's short guess then."""
        self.assertIsNone(self.at("exceeded retry limit, last status: 429 Too Many Requests"))
        self.assertIsNone(self.at("try again in 30 days"), "past eight days is not a reading")
        self.assertIsNone(self.at(None))


if __name__ == "__main__":
    unittest.main()
