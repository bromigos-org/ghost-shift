"""What each scheduled run did, in the company's jobs channel
(agentlib/jobposts.py): one line a recent run, the digest's TL;DR or "nothing
new", tickets filed, a failed or missed run with its reason, the run's place
in the app linked, a doctor only when it found something, keyed by the run,
and what the run's acts made and cost ("made 2 images, 42 credits")."""
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import actrequests, jobposts
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
SESSION = "ses_" + "a" * 26
DIGEST = """*Written by the lab's model.*

**TL;DR:** Of 16 features merged in the window, the site shows 8 as shipped [src: brodec#474]. Four are still under Coming next.

**Gaps**
"""


def event(job, result, at=NOW - timedelta(minutes=20), kind="digest", tickets=None, words=None, digest=7, run_id=46800000001):
    run = {"at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "result": result, "words": words, "tickets": tickets,
           "digest_url": f"https://github.com/example-org/control/issues/{digest}" if digest else None,
           "url": f"https://github.com/example-org/control/actions/runs/{run_id}" if run_id else None}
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


RUN = 46800000001
IMAGE = {"act": "make_image", "arguments": {"prompt": "the launch banner"}, "why": "the guide needs a banner"}


def acts_digest(job="site-keeper", run=RUN, count=2) -> str:
    """A digest whose run asked for acts, its request block written by the
    file job's own code (actrequests.block)."""
    return DIGEST + "\n" + actrequests.block(job, run, [IMAGE] * count)


def broker_result(n, job="site-keeper", run=RUN, result="made", cost=21, unit="credits", act="make_image"):
    """One act's result as the tracker step keeps the broker's answer
    (scripts/tickets_tick.py `admin_act`, the keys it copies), with the
    period's totals as broker/acts.py answers them."""
    return {"kind": "act", "number": 7, "key": actrequests.key(job, run, n), "act": act, "result": result, "why": "ok",
            "made": {"id": f"img{n}", "link": f"https://studio.example/i/{n}", "status": "done"}, "cost": cost, "unit": unit,
            "spent": 42, "budget": 500, "left": 458, "period": "2026-W49", "estimate": None}


def status_note(results, user=ACTIONS_BOT) -> dict:
    """The Status step's comment on the digest (scripts/status.py
    `acts_on_digests`: actrequests.digest_note), as GitHub lists it."""
    return {"user": {"login": user}, "body": actrequests.digest_note(results)}


def ledger_line(n, job="site-keeper", run=RUN, act=IMAGE, user=ACTIONS_BOT) -> dict:
    """One act's line in the Acts ledger as Act writes it (scripts/act.py
    `make_act`: actrequests.comment), as GitHub lists the comment."""
    note = f"asked for by the scheduled job's run {run} (digest #7): {act['why']}"
    return {"user": {"login": user}, "body": actrequests.comment(actrequests.key(job, run, n), 46900000009, act, note)}


def ledger(*lines) -> list:
    """The Acts ledger's lines as the tick reads them (actrequests.lines)."""
    return actrequests.lines(list(lines), ACTIONS_BOT)


class ActsInThePost(unittest.TestCase):
    def posts(self, *events, body=None, comments=None, lines=None, now=NOW):
        notes = {7: comments} if comments is not None else {}
        read_acts = lambda number: actrequests.made_results(notes[number], ACTIONS_BOT) if number in notes else None  # noqa: E731
        written = ledger(ledger_line(1), ledger_line(2)) if lines is None else lines
        return jobposts.posts_of("example-co", list(events), set(), {7: body or acts_digest()}.get, now, read_acts, lambda: written)

    def test_two_acts_of_a_run_say_made_2_images_42_credits(self):
        (post,) = self.posts(event("site-keeper", "filed", tickets=1), comments=[status_note([broker_result(1), broker_result(2)])])
        self.assertIn("made 2 images, 42 credits", post["text"])
        self.assertEqual(post["text"], "Site keeper: Of 16 features merged in the window, the site shows 8 as shipped. "
                                       "It filed 1 ticket and made 2 images, 42 credits.")
        self.assertEqual(post["key"], "site-keeper-20261202-1740", "keyed by the run as before")

    def test_a_run_with_no_acts_says_nothing_made(self):
        (post,) = self.posts(event("site-keeper", "filed", tickets=2), body=DIGEST, comments=[], lines=[])
        self.assertNotIn("made", post["text"])
        self.assertEqual(post["text"], "Site keeper: Of 16 features merged in the window, the site shows 8 as shipped. It filed 2 tickets.")
        (quiet,) = self.posts(event("rice-watch", "nothing", digest=None))
        self.assertNotIn("made", quiet["text"])

    def test_only_this_runs_made_acts_count(self):
        lines = ledger(ledger_line(1), ledger_line(2), ledger_line(3), ledger_line(1, run=RUN + 1), ledger_line(1, job="ui-scout"))
        results = [broker_result(1), broker_result(2, result="refused", cost=None), broker_result(3, result="unknown", cost=30),
                   broker_result(1, run=RUN + 1, cost=99), broker_result(1, job="ui-scout", cost=99), broker_result(4, cost=99)]
        (post,) = self.posts(event("site-keeper", "filed"), body=acts_digest(count=3), comments=[status_note(results)], lines=lines)
        self.assertTrue(post["text"].endswith(" It made 1 image, 21 credits."), post["text"])

    def test_acts_of_another_run_of_the_same_job_are_never_this_runs(self):
        # The digest asks for run RUN's acts; the catalog's run is another: no clause, nothing held.
        lines = ledger(ledger_line(1, run=RUN + 1), ledger_line(2, run=RUN + 1))
        notes = [status_note([broker_result(1, run=RUN + 1), broker_result(2, run=RUN + 1)])]
        (post,) = self.posts(event("site-keeper", "filed", run_id=RUN + 2), comments=notes, lines=lines)
        self.assertNotIn("made", post["text"])
        (post,) = self.posts(event("site-keeper", "filed", run_id=RUN + 1), body=acts_digest(run=RUN + 1), comments=notes, lines=lines)
        self.assertIn("made 2 images, 42 credits", post["text"])

    def test_a_note_someone_else_wrote_is_not_read_and_the_run_waits_for_its_acts(self):
        forged = status_note([broker_result(1, cost=1), broker_result(2, cost=1)], user="someone")
        self.assertEqual(self.posts(event("site-keeper", "filed"), comments=[forged]), [], "held: its acts are not answered yet")
        (late,) = self.posts(event("site-keeper", "filed", at=NOW - timedelta(minutes=jobposts.ACTS_WAIT_MINUTES + 1)), comments=[forged])
        self.assertNotIn("made", late["text"], "after the wait, posted without")

    def test_the_run_waits_for_every_one_of_its_acts(self):
        one_of_two = [status_note([broker_result(1)])]
        self.assertEqual(self.posts(event("site-keeper", "filed"), comments=one_of_two), [], "act 2 has no result yet")
        others_only = [status_note([broker_result(1, run=RUN + 1), broker_result(2, job="ui-scout")])]
        self.assertEqual(self.posts(event("site-keeper", "filed"), comments=others_only), [], "a note of other runs answers nothing of this one")
        self.assertEqual(self.posts(event("site-keeper", "filed"), comments=[status_note([broker_result(1), broker_result(2)])], lines=[]), [],
                         "the acts are not in the ledger yet")
        (late,) = self.posts(event("site-keeper", "filed", at=NOW - timedelta(minutes=jobposts.ACTS_WAIT_MINUTES + 1)), comments=one_of_two)
        self.assertTrue(late["text"].endswith(" It made 1 image, 21 credits."), late["text"])

    def test_a_note_said_again_counts_its_acts_once(self):
        note = status_note([broker_result(1), broker_result(2)])
        (post,) = self.posts(event("site-keeper", "filed"), comments=[note, note])
        self.assertTrue(post["text"].endswith(" It made 2 images, 42 credits."), post["text"])
        replay = status_note([broker_result(2, result="present", cost=21)])
        (post,) = self.posts(event("site-keeper", "filed"), comments=[note, replay])
        self.assertTrue(post["text"].endswith(" It made 2 images, 42 credits."), post["text"])

    def test_acts_with_a_free_act_and_two_units(self):
        video = {**IMAGE, "act": "make_video"}
        draft = {**IMAGE, "act": "draft_in_calendar"}
        lines = ledger(ledger_line(1, act=video), ledger_line(2), ledger_line(3, act=draft), ledger_line(4, act=video))
        results = [broker_result(1, act="make_video", cost=12.5, unit="usd"), broker_result(2, cost=0.25),
                   broker_result(3, act="draft_in_calendar", cost=0), broker_result(4, act="make_video", result="present", cost=0.5, unit="usd")]
        (post,) = self.posts(event("site-keeper", "filed"), body=acts_digest(count=4), comments=[status_note(results)], lines=lines)
        self.assertTrue(post["text"].endswith(" It made 2 videos, 1 image and 1 draft in calendar act, 13 usd and 0.25 credits."), post["text"])

    def test_an_inconclusive_replay_preserves_the_confirmed_image_and_cost(self):
        for replay_result, cost in (("refused", None), ("failed", 0), ("unknown", 30)):
            with self.subTest(replay_result=replay_result):
                reply = broker_result(2, result=replay_result, cost=cost)
                reply["made"] = None
                reply["why"] = {"refused": "in_flight", "failed": "tool_error", "unknown": "outcome_unknown"}[replay_result]
                notes = [status_note([broker_result(1), broker_result(2)]), status_note([reply])]
                (post,) = self.posts(event("site-keeper", "filed"), comments=notes)
                self.assertTrue(post["text"].endswith(" It made 2 images, 42 credits."), post["text"])

    def test_the_acts_note_keeps_its_words_and_hides_its_line(self):
        note = actrequests.digest_note([broker_result(1), broker_result(2)])
        self.assertIn("- Made make_image `img1` (https://studio.example/i/1): 21 credits", note)
        hidden = note.split("<!-- agent-acts-made ", 1)[1]
        for word in ("img1", "studio.example", "prompt", "banner"):
            self.assertNotIn(word, hidden, "only key, act, result, cost and unit")
        self.assertIsNone(actrequests.made_results([], ACTIONS_BOT))
        self.assertIsNone(actrequests.made_results([{"user": {"login": ACTIONS_BOT}, "body": "A comment."}], ACTIONS_BOT))
        bad = {"user": {"login": ACTIONS_BOT}, "body": '<!-- agent-acts-made [{"key":"x","act":"make_image","result":"made","cost":-1,"unit":"credits"}] -->'}
        self.assertEqual(actrequests.made_results([bad], ACTIONS_BOT), [], "a line of another shape counts nothing")

if __name__ == "__main__":
    unittest.main()
