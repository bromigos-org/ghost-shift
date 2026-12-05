"""What each scheduled run did, in the company's jobs channel
(agentlib/jobposts.py): one line a recent run, the digest's TL;DR or "nothing
new", tickets filed, a failed or missed run with its reason, the run's place
in the app linked, a doctor only when it found something, keyed by the run."""
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import jobposts

NOW = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
SESSION = "ses_" + "a" * 26
DIGEST = """*Written by the lab's model.*

**TL;DR:** Of 16 features merged in the window, the site shows 8 as shipped [src: brodec#474]. Four are still under Coming next.

**Gaps**
"""


def event(job, result, at=NOW - timedelta(minutes=20), kind="digest", tickets=None, words=None, digest=7):
    run = {"at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "result": result, "words": words, "tickets": tickets,
           "digest_url": f"https://github.com/example-org/control/issues/{digest}" if digest else None}
    return {"type": "schedule.changed", "session": {"anchor": f"schedule:{job}", "id": SESSION},
            "source": {"adapter": "catalog"}, "payload": {"id": job, "title": job.replace("-", " ").capitalize(), "kind": kind, "last_run": run}}


class JobPosts(unittest.TestCase):
    def posts(self, *events, pages=(), digests=None):
        digests = {7: DIGEST} if digests is None else digests
        return jobposts.posts_of("example-co", list(events), set(pages), digests.get, NOW)

    def test_a_filed_run_says_its_tldr_tickets_and_links_its_place(self):
        (post,) = self.posts(event("site-keeper", "filed", tickets=2), pages=("site-keeper",))
        self.assertEqual(post["text"], "Site keeper: Of 16 features merged in the window, the site shows 8 as shipped. It filed 2 tickets.")
        self.assertEqual((post["schedule"], post["page"]), ("site-keeper", True))
        self.assertEqual(post["links"], [{"href": f"/c/example-co/s/{SESSION}", "title": "The digest and the run"}])
        self.assertEqual(post["key"], "site-keeper-20261202-1740")

    def test_nothing_new_failed_and_missed(self):
        quiet, failed, missed = self.posts(event("rice-watch", "nothing", digest=None), event("ui-scout", "failed", words="the gateway timed out"),
                                           event("docs-keeper", "missed", words=None))
        self.assertEqual(quiet["text"], "Rice watch: nothing new")
        self.assertEqual(failed["text"], "Ui scout: the run failed: the gateway timed out")
        self.assertEqual(missed["text"], "Docs keeper: the run was missed: it did not start in its window")
        self.assertEqual(self.posts(event("site-keeper", "filed", digest=8))[0]["text"], "Site keeper: nothing new", "an unreadable digest")

    def test_a_doctor_speaks_only_when_it_found_something_and_old_runs_are_left(self):
        self.assertEqual(self.posts(event("shift-doctor", "nothing", kind="doctor", digest=None)), [])
        self.assertEqual(self.posts(event("shift-doctor", "failed", kind="doctor")), [])
        self.assertEqual(len(self.posts(event("shift-doctor", "filed", kind="doctor"))), 1)
        self.assertEqual(self.posts(event("site-keeper", "filed", at=NOW - timedelta(hours=7))), [], "older than the window")
        self.assertEqual(self.posts(event("site-keeper", "running")), [])

    def test_the_tldr_reads_a_heading_too_and_takes_out_ids(self):
        self.assertEqual(jobposts.tldr("## TL;DR\n- Run 46837631925 fixed the login (GS-12). More.\n"), "Run fixed the login.")
        self.assertIsNone(jobposts.tldr("No summary here."))


if __name__ == "__main__":
    unittest.main()
