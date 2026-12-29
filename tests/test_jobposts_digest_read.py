"""The session store's run reads each filed run's digest from GitHub for
the jobs channel (scripts/session_tick.py `job_posts_of`, `read_digest`).
A read that fails says "nothing new" as before, but is a warning on the run
naming the digest and the error, never silent: a GitHub outage would
otherwise look like digests with no TL;DR and runs posted without what
their acts cost (control#5751)."""
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github  # noqa: E402
import session_tick  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_jobposts import DIGEST, NOW, acts_digest, event  # noqa: E402


class ADigestThatCannotBeRead(unittest.TestCase):
    def reader(self, body):
        """A real Reader over the repository's fake GitHub with the digest #7."""
        gh = fake_github.FakeGitHub()
        gh.repos.append(fake_github.repo(fake_github.CONTROL))
        gh.items[fake_github.CONTROL] = [{"number": 7, "title": "Site keeper digest", "body": body, "state": "open", "labels": []}]
        return session_tick.Reader(gh, fake_github.cfg(), NOW, False)

    def test_a_failed_read_is_a_warning_naming_the_digest_and_the_status(self):
        reader = self.reader(acts_digest())
        # GitHub.issue is a plain GET (agentlib/github.py `issue`); GitHub.get raises GitHubError on an
        # answer that is not 2xx, so a 502 from GitHub reaches read_digest as this error.
        with patch.object(reader.gh, "issue", side_effect=GitHubError(502, "GET", "repos/example-org/control/issues/7", "Bad Gateway")):
            (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertEqual(post["text"], "Site keeper: nothing new", "posted as before, without a TL;DR")
        found = [w for w in reader.warnings if "digest #7" in w]
        self.assertEqual(len(found), 1, reader.warnings)
        self.assertIn("502", found[0])

    def test_a_digest_gone_from_github_is_a_warning_too(self):
        reader = self.reader(DIGEST)
        reader.gh.items[fake_github.CONTROL] = []
        reader.gh.missing.add((fake_github.CONTROL, 7))           # the fake answers 404, as GitHub does for an issue it has not
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertEqual(post["text"], "Site keeper: nothing new")
        self.assertTrue(any("digest #7" in w and "404" in w for w in reader.warnings), reader.warnings)

    def test_a_digest_that_reads_adds_no_warning(self):
        reader = self.reader(DIGEST)
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertIn("Of 16 features merged", post["text"])
        self.assertFalse([w for w in reader.warnings if "digest" in w], reader.warnings)


if __name__ == "__main__":
    unittest.main()
