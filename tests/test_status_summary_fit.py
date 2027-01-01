"""The Status issue against its own limit (control#4693).

2026-12-17 04:41 UTC: the Status issue (control#11) was 70,080 characters
against its limit of 60,000, every list cut to one card, the 64 schedules
alone 27,664 characters, and nothing said it was over. Since then the issue is
a summary (agentlib/feedtext.py `render_summary`, feed.STATUS_BODY_LIMIT):
these tests hold it to that limit with a feed as large as the real one, with
more than one card in each section it shows and the owner's first, and the
shift doctor (`github_documents`) says so when even one card a list passes
the limit and the text is cut."""

import functools
import json
import re
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
import fake_tick
import test_status
from agentlib import doctor, feed, feedtext

NOW = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)


def real_sized() -> dict:
    """A feed as large as the tick's of 2026-12-17: 64 schedules, 40 cards
    worked on, 15 Needs-you cards that are the owner's and 22 that are
    VECTOR's, 200 warnings, the company's rules and the lead's blocks."""
    f = test_status.Lanes.vector_heavy(None)
    owner = next(e for e in f["needs_person"] if e.get("owner_level") is True)
    f["needs_person"] = [dict(owner, issue=900 + n, title=f"Owner card {n}") for n in range(15)] + f["needs_person"]
    f["lanes"][0].update(count=16)
    f["schedules"] = [dict(f["schedules"][0], id=f"job-{n}", note="n" * 2000) for n in range(64)]
    f["working"] = [dict(f["working"][0], issue=600 + n, title="w" * 200) for n in range(40)]
    f["warnings"] = ["z" * 300] * 200
    f["rules"] = [{"id": f"rule-{n}", "rule": "r" * 900} for n in range(220)]
    return f


def sections(body: str) -> dict:
    """Each `### ` section of a body: its card lines ("- **...").."""
    out = {}
    for part in body.split("\n### ")[1:]:
        heading, _, rest = part.partition("\n")
        out[heading] = [line for line in rest.split("\n") if line.startswith("- **")]
    return out


def overgrown(parts: int = 700) -> dict:
    """A feed whose summary passes the limit even with one card a list: a
    headline of more parts than ever, each held to its own cap but the line not."""
    return dict(real_sized(), headline=" \u00b7 ".join(f"{n} waiting on part {n}" for n in range(parts)))


@functools.lru_cache(maxsize=None)
def _partly_cut_parts() -> int:
    for parts in range(300, 2000, 5):
        fit = feed.status_fit(overgrown(parts))
        if fit["cut"] and fit["lost"] > 0 and not fit["dropped"]:
            return parts
    raise AssertionError("no headline length cuts lines but keeps every heading")


def partly_cut() -> dict:
    """The smallest overgrown feed whose summary is cut at a line's end with
    every section's heading still in the body: found by growing the headline,
    not a fixed count, so the test holds when a row's text changes."""
    return overgrown(_partly_cut_parts())


def kept(fit: dict) -> dict:
    """What the doctor's collector keeps of a fit: all but the body."""
    return {key: value for key, value in fit.items() if key != "body"}


class Fits(unittest.TestCase):
    def test_a_feed_as_large_as_the_real_one_fits_with_more_than_one_card_a_list(self):
        f = real_sized()
        self.assertGreater(len(json.dumps(f)), 450_000, "as large as the live feed of that night")
        self.assertEqual(len(f["schedules"]), 64)
        fit = feed.status_fit(f)
        self.assertEqual((fit["cut"], fit["share"], fit["dropped"]), (False, 1, []), "every section keeps all its rows, no text cut")
        self.assertLessEqual(len(fit["body"]), feed.STATUS_BODY_LIMIT)
        self.assertLess(len(fit["body"]), 60_000, "under the 60,000 the ticket names")
        self.assertEqual(fit["body"], feed.status_body(f))
        shown = sections(fit["body"])
        self.assertEqual(list(shown), ["Needs you", "Working", "Warnings"])
        self.assertEqual({heading: len(rows) for heading, rows in shown.items()}, {"Needs you": 10, "Working": 10, "Warnings": 5})
        self.assertIn("Owner card 0", shown["Needs you"][0], "the owner's cards first")
        self.assertNotIn("Stopped ticket", fit["body"], "VECTOR's cards are not the owner's")

    def test_twice_the_schedules_do_not_grow_it(self):
        f = real_sized()
        more = dict(f, schedules=[dict(f["schedules"][0], id=f"job-{n}", note="n" * 2000) for n in range(128)])
        self.assertEqual(feed.status_body(more), feed.status_body(f), "room for growth: the schedules are not in the issue")

    def test_a_summary_that_needs_the_text_cut_says_so(self):
        fit = feed.status_fit(overgrown())
        self.assertTrue(fit["cut"])
        self.assertEqual(fit["share"], 10, "every row cut first")
        self.assertGreater(fit["chars"], feed.STATUS_BODY_LIMIT)
        self.assertLessEqual(len(fit["body"]), feed.STATUS_BODY_LIMIT)
        self.assertTrue(fit["dropped"], "whole sections fell off the end")
        for heading in fit["dropped"]:
            self.assertNotIn(f"### {heading}", fit["body"])
        self.assertGreater(fit["lost"], 0)
        self.assertIsNotNone(feedtext.summary_times(fit["body"]), "its last line is whole")

    def test_a_cut_that_keeps_every_heading_still_counts_the_lines_it_lost(self):
        fit = feed.status_fit(partly_cut())
        self.assertEqual((fit["cut"], fit["dropped"]), (True, []))
        self.assertGreater(fit["lost"], 0)
        self.assertLessEqual(len(fit["body"]), feed.STATUS_BODY_LIMIT)


def check(fit):
    return doctor.check_github_documents({"taken_at": doctor.iso(NOW), "control_repo": "agents", "kept_documents": [],
                                          "doc_sizes": {}, "status_summary": fit})


class Doctor(unittest.TestCase):
    def test_the_doctor_says_when_the_body_passed_its_limit_after_the_last_cut(self):
        fit = feed.status_fit(overgrown())
        (finding,) = check(kept(fit))
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action, finding.repo, finding.lane),
                         ("github_documents:status_summary", "github_documents", "slow", "ticket", "agents", "lead"))
        # The sections missing are read from the body the issue would get,
        # not from what summary_fit says it dropped.
        missing = [h for h in ("Needs you", "Working", "Warnings") if f"\n### {h}\n" not in fit["body"]]
        shown = [h for h in ("Needs you", "Working", "Warnings") if h not in missing]
        self.assertTrue(missing, "the cut left whole sections out of the body")
        named = finding.summary.partition("not shown at all: ")[2]
        for heading in missing:
            self.assertIn(heading, named)
        for heading in shown:
            self.assertNotIn(heading, named, "a section still in the body is not named as missing")
        self.assertIn(f"over its own limit of {feed.STATUS_BODY_LIMIT:,}", finding.summary)
        (partly,) = check(kept(feed.status_fit(partly_cut())))
        self.assertRegex(partly.summary, r"cut at a line's end: [0-9,]+ of its lines are not shown\.$")
        self.assertEqual(partly.fingerprint, finding.fingerprint, "one finding while it holds")
        self.assertIn("## Done when", finding.ticket_body)
        moved = dict(fit, chars=fit["chars"] + 900)
        self.assertEqual(finding.fingerprint, check(kept(moved))[0].fingerprint,
                         "a size that moves is not a new finding")

    def test_the_doctors_ticket_counts_what_the_issue_really_lost(self):
        # What the owner would have read with one card a list is measured on
        # its own: the same feed given the least room in which it is not cut, so
        # nothing is cut. Set against the body the issue gets, it shows how
        # long the uncut body was, which card lines and which sections the
        # cut took; the doctor's ticket must say exactly that.
        for f in (overgrown(), partly_cut()):
            shown = {k: v for k, v in f.items() if k not in feed.MIRROR_ONLY}
            issue = feed.status_body(f)
            low, high = feed.STATUS_BODY_LIMIT, 200_000  # the least room in which nothing is cut
            while high - low > 1:
                mid = (low + high) // 2
                low, high = (low, mid) if not feedtext.summary_fit(shown, mid)["cut"] else (mid, high)
            uncut = feedtext.summary_fit(shown, high)["body"]
            self.assertGreater(len(uncut), feed.STATUS_BODY_LIMIT)
            self.assertLessEqual(len(issue), feed.STATUS_BODY_LIMIT)
            cards = lambda body: re.findall(r"(?m)^- .*$", body)
            lost = len(cards(uncut)) - len(cards(issue))
            gone = [h for h in re.findall(r"(?m)^### (.*)$", uncut) if f"\n### {h}\n" not in issue]
            self.assertGreater(lost, 0, "the cut took card lines")
            (finding,) = check(kept(feed.status_fit(f)))
            self.assertIn(f"was {len(uncut):,} characters with one card a list", finding.summary)
            self.assertIn(f"cut at a line's end: {lost:,} of its lines are not shown", finding.summary)
            named = finding.summary.partition("not shown at all: ")[2].rstrip(".")
            self.assertEqual(named.split(", ") if named else [], gone, "exactly the sections missing from the issue")
            self.assertIn(finding.summary, finding.ticket_body, "the ticket carries what was measured")

    def test_the_doctor_says_nothing_while_it_fits(self):
        fit = feed.status_fit(real_sized())
        self.assertEqual(check(kept(fit)), [])
        self.assertEqual(check(None), [])
        self.assertEqual(check({"cut": True}), [], "a fit it cannot read says nothing")

    def test_the_doctor_collector_reads_it_from_the_ticks_feed(self):
        def collector(the_feed):
            gh = fake_tick.keeps(mock.Mock(), the_feed)
            gh.paginate.return_value = []
            return doctor_steps.Collector(gh, "acme", [], NOW, control_repo="agents")

        over = overgrown()
        found = collector(over).status_summary()
        self.assertEqual((found["cut"], found["limit"]), (True, feed.STATUS_BODY_LIMIT))
        self.assertNotIn("body", found, "the body is not kept in the doctor's data")
        self.assertEqual(found["dropped"], feed.status_fit(over)["dropped"])
        self.assertFalse(collector(real_sized()).status_summary()["cut"])


if __name__ == "__main__":
    unittest.main()
