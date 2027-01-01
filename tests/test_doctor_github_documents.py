"""The shift doctor's `github_documents`: what we keep on GitHub, held against
what GitHub takes, and the doctor's own issue kept small (2026-12-17: the
Status issue was 70,079 characters and the doctor's own 106,122, and nothing
had said either was growing)."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
import fake_tick
from agentlib import doctor, feed, feedtext, ledgerwrite, schedules

NOW = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)
BOT = {"login": "github-actions[bot]"}


def document(number, title, body_chars=0, comments=0, days_old=16):
    return {"number": number, "title": title, "url": f"https://github.com/acme/agents/issues/{number}", "body_chars": body_chars, "comments": comments,
            "created_at": doctor.iso(NOW - timedelta(days=days_old))}


def check(documents, sizes=None):
    return doctor.check_github_documents({"taken_at": doctor.iso(NOW), "control_repo": "agents", "kept_documents": documents, "doc_sizes": sizes or {}})


class Documents(unittest.TestCase):
    def test_the_night_of_2026_12_17(self):
        documents = [document(11, "Status", 70079), document(48, "Shift doctor", 106122)]
        sizes = {"11": [["2026-12-14", 58079, "characters"], ["2026-12-17", 70079, "characters"]], "48": [["2026-12-17", 106122, "characters"]]}
        status, own = check(documents, sizes)
        self.assertEqual((status.key, status.severity, status.action, status.repo, status.lane), ("github_documents:11", "block", "ticket", "agents", "lead"))
        self.assertEqual(status.summary, "Status (#11) is at 70,079 of 65,536 characters (107%); +4,000 characters a day over the last 3 day(s).")
        self.assertIn("## Done when", status.ticket_body)
        self.assertIn("known from tomorrow on", own.summary)

    def test_it_warns_from_80_percent_and_not_before(self):
        self.assertEqual(check([document(11, "Status", 52428)]), [])
        (finding,) = check([document(11, "Status", 52429)])
        self.assertEqual((finding.severity, finding.title), ("slow", "Status is near what it may hold"))
        self.assertEqual(finding.fingerprint, check([document(11, "Status", 60000)])[0].fingerprint, "a size that moves is not a new finding")

    def test_the_ticks_feed_is_held_to_what_its_file_takes(self):
        self.assertEqual(check([{"number": 0, "title": "The tick's status feed", "url": "", "feed_bytes": 454822}]), [])
        self.assertEqual(check([{"number": 0, "title": "The tick's status feed", "url": "", "feed_bytes": 992473, "mirror_bytes": 947267}]), [], "24 December 2026")
        (finding,) = check([{"number": 0, "title": "The tick's status feed", "url": "", "feed_bytes": 3240000, "mirror_bytes": 1000,
                             "parts": [("rules", 212538), ("waiting", 141374), ("for_lead", 130175)]}])
        self.assertIn(f"3,240,000 of {feed.FILE_FEED_BYTES:,} bytes (81%)", finding.summary)
        self.assertIn("Its largest parts, in bytes: `rules` 212,538, `waiting` 141,374, `for_lead` 130,175.", finding.evidence)
        (finding,) = check([{"number": 0, "title": "The tick's status feed", "url": "", "feed_bytes": 1300000, "mirror_bytes": 1290000}])
        self.assertIn(f"1,290,000 of {feed.MIRROR_FEED_BYTES:,} bytes in the lab's copy (82%)", finding.summary, "said before the lab's copy is cut too")
        self.assertEqual(finding.severity, "slow")

    def test_a_ledger_goes_on_by_itself_and_is_a_line_not_a_ticket(self):
        self.assertEqual(doctor.LEDGER_MOVES_AT, ledgerwrite.WRITE_LIMIT)
        (finding,) = check([document(319, "Runs 2026-12", 649, 2500), document(3471, "Runs 2026-12", 649, 1308),
                            document(317, "Accounts 2026-12", 649, 2400), document(2755, "Accounts 2026-12", 649, 2400),
                            document(507, "Waits 2026-12", 649, 1772)])
        self.assertEqual((finding.key, finding.severity, finding.action), ("github_documents:ledgers", "info", "none"))
        self.assertEqual(finding.evidence, ["Accounts 2026-12 (#2755): 2,400 of 2,500 comments (96%), about 300 lines a day; it goes on in a new issue at 2,400."])

    def test_a_ledger_that_did_not_go_on_is_a_ticket(self):
        ticket, _line = check([document(323, "Split 2026-12", 649, 2470)])
        self.assertEqual((ticket.key, ticket.action), ("github_documents:323", "ticket"))
        self.assertIn("2,470 of 2,500 comments (99%)", ticket.summary)
        (other,) = check([document(90, "A page with many comments", 649, 2100)])
        self.assertEqual(other.action, "ticket", "an issue that is no ledger does not go on by itself")

    def test_the_sizes_are_kept_once_a_day_for_what_is_over_half(self):
        before = {"11": [[f"2026-12-{d:02d}", 30000 + d, "characters"] for d in range(8, 17)] + [["2026-12-17", 1, "characters"]], "77": [["2026-12-16", 1, "characters"]]}
        kept = doctor.document_sizes([document(11, "Status", 40000), document(12, "Small", 30000), document(323, "Split 2026-12", 649, 2300)], before, NOW)
        self.assertEqual(list(kept), ["11"])
        self.assertEqual((len(kept["11"]), kept["11"][0], kept["11"][-1]), (doctor.DOC_DAYS, ["2026-12-10", 30010, "characters"], ["2026-12-17", 40000, "characters"]))

    def test_nothing_read_says_nothing(self):
        self.assertEqual(check([]), [])
        self.assertEqual(doctor.check_github_documents({}), [])

    def test_the_collector_measures_every_state_issue_and_the_feed(self):
        the_feed = {"schema": 1, "generated_at": "2026-12-17T04:59:53Z", "tick_url": "https://github.com/acme/agents/actions/runs/700", "stale_after": "2026-12-17T06:29:53Z"}
        gh = fake_tick.keeps(mock.Mock(), the_feed)
        gh.paginate.return_value = [
            {"number": 11, "title": "Status", "user": BOT, "body": feedtext.render_summary(dict(the_feed, generated_at="2026-12-17T01:00:00Z"), 9000), "comments": 0, "created_at": "2026-11-28T00:00:00Z"},
            {"number": 317, "title": "Accounts 2026-12", "user": BOT, "body": "x" * 649, "comments": 2400, "created_at": "2026-12-01T00:00:00Z"},
            {"number": 5, "title": "A pull", "pull_request": {}, "body": "x"}]
        collector = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="agents")
        found = {d["number"]: d for d in collector.kept_documents()}
        self.assertEqual(sorted(found), [0, 11, 317])
        self.assertEqual((found[317]["body_chars"], found[317]["comments"]), (649, 2400))
        self.assertEqual((found[0]["feed_bytes"], found[0]["mirror_bytes"]), (len(json.dumps(the_feed, separators=(",", ":"))),) * 2)
        self.assertEqual(found[0]["parts"][0], ("tick_url", len(the_feed["tick_url"]) + 2))
        self.assertEqual(collector.status_issue_written(), "2026-12-17T01:00:00Z")
        self.assertEqual(gh.paginate.call_count, 1, "no listing of its own")

    def test_it_is_registered(self):
        self.assertIn("github_documents", dict(doctor.CHECKS))
        self.assertIn("github_documents", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("github_documents", schedules.DOCTOR_CHECKS)


class ItsOwnIssue(unittest.TestCase):
    """The doctor's memory is in its issue: it must never be the one GitHub refuses."""

    def test_a_large_state_and_hundreds_of_findings_stay_small(self):
        findings = [doctor.Finding(f"argo:{n}", "argo", "block", f"Argo app {n} is Degraded", "s" * 300, [], "ticket", "lab-infra", {"n": n}) for n in range(300)]
        state, _ = doctor.update_state({"workflow_cache": {f"repo-{n}": {"tree": "a" * 40, "tools": {"go": "x" * 200}} for n in range(60)},
                                        "doc_sizes": {"11": [["2026-12-17", 1, "characters"]]}}, findings, NOW)
        self.assertGreater(len(json.dumps(state)), doctor.DOC_BODY_CHARS)
        body = doctor.render_issue(state, findings, "act", "https://github.com/acme/agents/actions/runs/1", [])
        self.assertLess(len(body), 0.8 * doctor.DOC_BODY_CHARS)
        self.assertEqual(doctor.read_state(body), state, "nothing of the memory is lost")
        self.assertRegex(body, r"- and [0-9]+ more: the latest run's report lists every one\.")

    def test_the_state_written_before_is_still_read(self):
        state = {"schema": 1, "findings": {"a": {"check": "argo"}}}
        self.assertEqual(doctor.read_state(f"x\n{doctor.STATE_START}\n{json.dumps(state)}\n{doctor.STATE_END}\n"), state)
        for broken in ('{"schema":1,"packed":"!!"}', '{"schema":1,"packed":"AAAA"}'):
            self.assertEqual(doctor.read_state(f"{doctor.STATE_START}\n{broken}\n{doctor.STATE_END}"), {})


if __name__ == "__main__":
    unittest.main()
