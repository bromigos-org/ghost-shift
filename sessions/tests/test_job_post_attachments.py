"""A card's attachments in the jobs channel (control#6185, part 1 of
ticket 5790): the tick's job post for a design pick carries the pictures of
the option set it picked, and the store keeps them on the post and reads
them back as the post's attachments, each with the option it shows.

- `check_job_posts` takes up to 6 `{kind: picture, path, option?}`, a plain
  repository path to an image file, and refuses the whole batch for any
  other shape (a `..`, an address, another kind, a page or a stored file's
  key, too many), as it refuses a link out of the app;
- the store keeps them on the post (`line_post.attachments`) and the
  channel's read gives them beside the job's link and page;
- a post without pictures reads as before;
- a ghost's or VECTOR's own post can't carry them (`check_post` has no such
  field). (A media writer's stored renders reach a work post's `renders`
  already: sessions/tests/test_work_posts.py, tests/test_workposts.py.)

The database tests need a Postgres (SESSIONS_TEST_DSN), as every store test.

    python3 -m unittest discover -s sessions/tests -p test_job_post_attachments.py
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
try:
    import test_channels as C  # noqa: E402  (needs psycopg, which the store's own tests install)
except ImportError:            # the shape checks below run without it; the stored ones are skipped
    C = None
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, MEMBER  # noqa: E402

A = {"kind": "picture", "path": "design/options/2026-12-08-mail/a-dark.webp", "option": "A"}
B = {"kind": "picture", "path": "design/options/2026-12-08-mail/b-dark.png", "option": "B"}


def run(**more):
    post = {"key": "design-pick-20261208-0930", "schedule": "design-pick", "text": "Design pick: option B reads best on the phone."}
    post.update(more)
    return post


class Checks(unittest.TestCase):
    def check(self, *posts):
        return S.check_job_posts({"schema": 1, "posts": list(posts)})

    def test_a_design_picks_pictures_are_taken(self):
        (post,) = self.check(run(attachments=[A, B]))
        self.assertEqual(post["pictures"], [A, B])
        (plain,) = self.check(run())
        self.assertEqual(plain["pictures"], [], "a post without pictures is as before")
        (no_option,) = self.check(run(attachments=[{"kind": "picture", "path": A["path"]}]))
        self.assertEqual(no_option["pictures"], [{"kind": "picture", "path": A["path"]}])

    def test_anything_else_refuses_the_batch(self):
        bad = [
            {"kind": "picture", "path": "design/../secrets/a.png"},
            {"kind": "picture", "path": "/etc/a.png"},
            {"kind": "picture", "path": "https://example.com/a.png"},
            {"kind": "picture", "path": "design/options/set/brief.md"},
            {"kind": "picture", "path": "design/options/set/a b.png"},
            {"kind": "picture", "path": "a.png"},
            {"kind": "picture", "path": A["path"], "option": "A B"},
            {"kind": "picture", "path": A["path"], "option": "x" * 25},
            {"kind": "picture", "path": A["path"], "url": "https://example.com"},
            {"kind": "clip", "path": "design/options/set/a.mp4"},
            {"kind": "page", "page": "pg_" + "a" * 26},
            {"kind": "picture", "key": "bromigos/9-1/a.png"},
            "design/options/set/a.png",
        ]
        for item in bad:
            with self.subTest(item=item):
                self.assertIsNone(self.check(run(attachments=[item])))
        self.assertIsNone(self.check(run(attachments=[A] * (S.MAX_JOB_PICTURES + 1))), "at most six")
        self.assertIsNone(self.check(run(attachments=A)), "a list, not one")

    def test_a_malformed_attachment_list_refuses_the_batch(self):
        # Only an absent field means "no pictures"; a value that is not a list is refused, even an empty one.
        for value in ({}, False, 0, "", None):
            with self.subTest(value=value):
                self.assertIsNone(self.check(run(attachments=value)))
        (empty,) = self.check(run(attachments=[]))
        self.assertEqual(empty["pictures"], [], "an empty list is no pictures")

    def test_a_media_writers_malformed_render_list_refuses_the_batch(self):
        # A work post's `renders` (the media writer's stored renders, agentlib/workposts.py) is absent or a list, as a
        # job post's pictures: {}, false, 0 and "" are refused, never read as "no renders".
        import channelwork
        post = {"key": "w1", "by": {"kind": "ghost", "ghost": "builder"}, "kind": "step", "thread": "app#7", "text": "Pushed a fix."}
        render = {"key": "bromigos/9-1/after.png", "state": "after", "caption": "The page after"}

        def check(**more):
            return channelwork.check_work_posts({"schema": 1, "posts": [{**post, **more}]}, {"builder"}, S._words)

        (kept,) = check(renders=[render])
        self.assertEqual(kept["renders"], [render])
        self.assertEqual(check()[0]["renders"], [], "absent is no renders")
        self.assertEqual(check(renders=[])[0]["renders"], [], "an empty list is no renders")
        for value in ({}, False, 0, "", None, render):
            with self.subTest(value=value):
                self.assertIsNone(check(renders=value))

    def test_a_ghosts_own_post_cannot_carry_pictures(self):
        post = {"schema": 1, "key": "k1", "target": {"kind": "company"}, "text": "Look.", "pictures": [A]}
        self.assertIsNone(S.check_post(post), "no such field on a channel post")
        plain = {k: v for k, v in post.items() if k != "pictures"}
        self.assertIsNotNone(S.check_post(plain))
        self.assertIsNone(S.check_post({**plain, "attachments": [A]}), "a channel post attaches pages only")


@unittest.skipUnless(DSN and C is not None, "SESSIONS_TEST_DSN is not set, or psycopg is not installed")
class Stored(C.ChannelsTest if C is not None else unittest.TestCase):
    """The store keeps a design pick's pictures on its post and reads them back."""

    def test_the_store_keeps_a_design_picks_pictures_and_reads_them_back(self):
        link = {"href": f"/c/bromigos/s/{ids.session_id(self.bromigos.id, 'schedule:design-pick')}", "title": "The digest and the run"}
        status, answer = self.jobs([run(links=[link], attachments=[A, B])])
        self.assertEqual((status, answer["results"][0]["result"]), (200, "posted"), answer)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            kept = conn.execute("SELECT attachments FROM line_post WHERE tenant_id = %s AND by_kind = 'job' AND post_key = %s",
                                (self.bromigos.id, "design-pick-20261208-0930")).fetchone()[0]
        self.assertEqual([a for a in kept if a["kind"] == "picture"], [A, B], "kept on the post, in order")
        status, read = self.read("company=jobs", sub=MEMBER)
        self.assertEqual(status, 200, read)
        (item,) = [i for i in read["items"] if i["kind"] == "post" and i["author"]["kind"] == "job" and i["text"].startswith("Design pick")]
        self.assertEqual([a for a in item["attachments"] if a["kind"] == "picture"], [A, B])
        self.assertEqual([a for a in item["attachments"] if a["kind"] == "link"], [{"kind": "link", **link}])
        posted = [e for e in self.events("company:jobs") if e["type"] == "line.posted"]
        self.assertIn(3, [e["payload"]["attachments"] for e in posted], "the event counts the link and both pictures, never their paths")

    def test_a_bad_picture_is_refused_with_its_batch(self):
        status, _answer = self.jobs([run(key="design-pick-20261209-0930", attachments=[{"kind": "picture", "path": "../a.png"}])])
        self.assertEqual(status, 400)

    def test_a_job_post_without_pictures_reads_as_before(self):
        status, answer = self.jobs([run(key="site-keeper-20261208-1740", schedule="site-keeper", text="Site keeper: nothing new")])
        self.assertEqual((status, answer["results"][0]["result"]), (200, "posted"), answer)
        status, read = self.read("company=jobs", sub=MEMBER)
        (item,) = [i for i in read["items"] if i["kind"] == "post" and i["text"] == "Site keeper: nothing new"]
        self.assertEqual(item["attachments"], [])


def load_tests(loader, tests, pattern):
    """Only this module's own tests: `Stored` borrows the channels' fixtures, not their tests."""
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(Checks))
    for name in sorted(n for n in vars(Stored) if n.startswith("test")):
        suite.addTest(Stored(name))
    return suite


if __name__ == "__main__":
    unittest.main()
