"""The session store's run reads what a run's acts made and cost from GitHub
(scripts/session_tick.py `job_posts_of`): the run's lines in the `Acts
<yyyy-mm>` ledger (Reader.comments, as every ledger) and the Status step's
note on its digest, github-actions[bot]'s alone, read only for a digest that
asked for acts; a read that fails is a warning and nothing there yet, never
a failed tick."""
import dataclasses
import os
import sys
import unittest
from datetime import timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github  # noqa: E402
import session_tick  # noqa: E402
from agentlib import actrequests  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_jobposts import DIGEST, NOW, acts_digest, broker_result, event, ledger_line  # noqa: E402


@patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class ReadsTheDigestsNote(unittest.TestCase):
    def reader(self, body, comments=(), lines=None):
        """A real Reader over the repository's fake GitHub: the digest #7,
        its comments, and this month's Acts ledger issue with the run's lines."""
        gh = fake_github.FakeGitHub()
        gh.repos.append(fake_github.repo(fake_github.CONTROL))
        gh.items[fake_github.CONTROL] = [{"number": 7, "title": "Site keeper digest", "body": body, "state": "open", "labels": []}]
        gh.comment_map[(fake_github.CONTROL, 7)] = list(comments)
        gh.state_issue(actrequests.TITLE, 50, [ledger_line(1), ledger_line(2)] if lines is None else lines, month=NOW.strftime("%Y-%m"))
        return session_tick.Reader(gh, fake_github.cfg(), NOW, False)

    def test_a_digest_with_acts_has_its_note_read_into_the_post(self):
        note = fake_github.comment(actrequests.digest_note([broker_result(1), broker_result(2)]), user=ACTIONS_BOT)
        reader = self.reader(acts_digest(), [note])
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertIn("made 2 images, 42 credits", post["text"])

    def test_a_digest_without_acts_is_not_asked_for_its_comments(self):
        reader = self.reader(DIGEST)
        reader.gh.fail["comments"] = AssertionError("comments read for a digest that asked for no acts")
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertNotIn("made", post["text"])

    def test_completed_note_uses_a_fresh_ledger_when_the_snapshot_lags(self):
        reader = self.reader(acts_digest(), lines=[ledger_line(1)])
        comments = reader.gh.comments

        def comments_during_publish(owner, name, number, since=None):
            # GitHub.comments lists issue comments (agentlib/github.py:1141).
            # Act writes the ledger before Status comments on the digest
            # (scripts/act.py make_act, scripts/status.py acts_on_digests).
            snapshot = comments(owner, name, number, since=since)
            if number == 50 and len(snapshot) == 1:
                reader.gh.comment_map[(name, 50)].append(ledger_line(2))
                note = actrequests.digest_note([broker_result(1), broker_result(2)])
                reader.gh.comment_map[(name, 7)].append(fake_github.comment(note, user=ACTIONS_BOT))
            return snapshot

        with patch.object(reader.gh, "comments", side_effect=comments_during_publish):
            # A cached read can also come from another job on the same tick.
            reader.comments(actrequests.TITLE, actrequests.MONTHS)
            (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertIn("made 2 images, 42 credits", post["text"])

    def test_a_failed_comments_read_is_a_warning_holds_the_run_then_posts_without(self):
        reader = self.reader(acts_digest())
        reader.gh.fail["comments"] = GitHubError(502, "GET", "comments", "Bad Gateway")
        self.assertEqual(session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")]), [])
        self.assertTrue(any("digest #7" in w and "502" in w for w in reader.warnings), reader.warnings)
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed", at=NOW - timedelta(minutes=61))])
        self.assertNotIn("made", post["text"])

    def test_the_acts_ledger_is_read_and_only_its_keys_count(self):
        # The tick wrote down (and sent) only act 1 of the run (a job's `may_create` caps it): the note's
        # result for key 2 was never this run's ledger line, so it is left out.
        note = fake_github.comment(actrequests.digest_note([broker_result(1), broker_result(2)]), user=ACTIONS_BOT)
        reader = self.reader(acts_digest(), [note], lines=[ledger_line(1)])
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertTrue(post["text"].endswith(" It made 1 image, 21 credits."), post["text"])
        reader = self.reader(acts_digest(), [note], lines=[])
        self.assertEqual(session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")]), [],
                         "no line in the ledger yet: the run waits")

    def test_an_acts_ledger_the_configuration_moves_is_read_from_the_store_and_read_again_when_fresh(self):
        reader = self.reader(acts_digest(), lines=[])
        reader.cfg = dataclasses.replace(reader.cfg, ledger_sources={"acts": "store"})
        reader.broker = "http://broker.test:8080"
        asked, body = [], {n: ledger_line(n)["body"] for n in (1, 2)}
        at = session_tick.markers.iso(NOW - timedelta(minutes=5))

        def fetch(broker, ledger, now, **_kw):
            asked.append(ledger)
            held = [{"key": "st-" + str(n) * 32, "comment_id": session_tick.ledgerread.DIRECT_ID_BASE + n, "mirror_issue": None, "month": at[:7], "body": body[n], "author": ACTIONS_BOT, "at": at,
                     "direct": True, "seq": n} for n in range(1, len(asked) + 1)]
            return {"schema": 1, "ledger": "acts", "months": session_tick.ledgerstore.months_back(now, 2), "fetched_at": session_tick.markers.iso(now), "lines": held, "complete": {"at": session_tick.markers.iso(NOW), "watermark": 7, "months": session_tick.ledgerstore.months_back(now, 2)}, "sources": [
                {"source": "github", "from": None, "to": "2026-01-01T00:00:00Z"}, {"source": "dual", "from": "2026-01-01T00:00:00Z", "to": "2026-01-03T00:00:00Z"},
                {"source": "store", "from": "2026-01-03T00:00:00Z", "to": None}]}

        with patch.object(session_tick.ledgers_fetch, "fetch_ledger", fetch), patch.object(session_tick.ledgers_fetch, "attach_refused", lambda broker, parts, now: [
                part["complete"].update(refused=[]) for part in parts.values()]):
            first = reader.comments(actrequests.TITLE, actrequests.MONTHS)
            again = reader.comments(actrequests.TITLE, actrequests.MONTHS)
            fresh = reader.comments(actrequests.TITLE, actrequests.MONTHS, fresh=True)
        self.assertEqual([len(first), len(again), len(fresh)], [1, 1, 2], reader.warnings)
        self.assertEqual(asked, ["acts", "acts"])

        def away(*_args, **_kw):
            raise session_tick.ledgers_fetch.NotDone("the lab is away")
        with patch.object(session_tick.ledgers_fetch, "fetch_ledger", away):
            self.assertEqual(reader.comments(actrequests.TITLE, actrequests.MONTHS, fresh=True), [])
        self.assertIn("the store's copy of the Acts ledger could not be fetched", reader.warnings[-2])
        self.assertIn("the Acts ledger could not be read (503)", reader.warnings[-1])
        self.assertIn(actrequests.TITLE, reader.failed, "GitHub's part of it is never the whole")


if __name__ == "__main__":
    unittest.main()
