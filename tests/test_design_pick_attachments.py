"""The writers fill in a card's attachment list for the store (control#6185,
part 1 of ticket 5790; docs/schedules.md, "The design pick"; docs/sessions.md,
"The jobs channel").

- design pick: the digest's own pick marker (the file job writes it, never
  the model) names the set; the tick reads that set's folder from the control
  repository's tree (`optionsets.set_pictures`, session_tick.py
  `job_posts_of`), and the run's job post carries its pictures as
  `attachments` (`{kind: picture, path, option}`, agentlib/jobposts.py), the
  shape the store's `check_job_posts` takes (sessions/tests/
  test_job_post_attachments.py). A run of any other job, a digest without the
  marker, or a tree that cannot be read carries none;
- media: a run's stored renders fill in a work post's `renders`, before and
  after first, at most 4 (agentlib/workposts.py), the shape the store's
  `check_work_posts` takes.

    python3 -m unittest discover -s tests -p test_design_pick_attachments.py
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import fake_github  # noqa: E402
import session_tick  # noqa: E402
import sessions as store  # noqa: E402  (the session store: what it refuses is what the writers must fill in)
from agentlib import jobposts, optionsets, prompts  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_jobposts import NOW, event  # noqa: E402
import test_workposts as W  # noqa: E402

SET = "2026-12-08-mail"
A, B = f"design/options/{SET}/a-dark.webp", f"design/options/{SET}/b-dark.png"
TREE = [f"design/options/{SET}/brief.md", A, B, f"design/options/{SET}/notes.txt", f"design/options/{SET}/deep/c.png",
        "design/options/2026-12-09-nav/brief.md", "design/options/2026-12-09-nav/a.png"]
PICTURES = [{"kind": "picture", "path": A, "option": "A"}, {"kind": "picture", "path": B, "option": "B"}]
DIGEST = "**TL;DR:** Option B reads best on the phone.\n\n" + optionsets.marker(SET) + "\n"


class SetPictures(unittest.TestCase):
    def test_the_sets_pictures_in_order_and_nothing_else(self):
        self.assertEqual(optionsets.set_pictures(TREE, "design/options", SET), PICTURES)
        self.assertEqual(optionsets.set_pictures(TREE, "design/options", "2026-12-10-gone"), [], "a set not in the tree")
        self.assertEqual(optionsets.set_pictures(TREE, "design/options", "BAD SET"), [])
        self.assertEqual(optionsets.set_pictures(TREE, "", SET), [], "a job without option sets")
        many = [f"design/options/{SET}/brief.md"] + [f"design/options/{SET}/{c}-x.png" for c in "abcdefghi"]
        self.assertEqual(len(optionsets.set_pictures(many, "design/options", SET)), optionsets.MAX_PICTURES)

    def test_only_the_digests_marker_names_the_set(self):
        self.assertEqual(optionsets.picked_in(DIGEST), SET)
        self.assertEqual(optionsets.picked_in("**TL;DR:** nothing.\n"), "")
        self.assertEqual(optionsets.picked_in(prompts.neutralise(optionsets.marker(SET))), "", "the model's text cannot write the marker")

    def test_what_it_fills_in_is_what_the_store_takes(self):
        post = {"key": "design-pick-20261202-1740", "schedule": "design-pick", "text": "Design pick: B.", "attachments": PICTURES}
        (kept,) = store.check_job_posts({"schema": 1, "posts": [post]})
        self.assertEqual(kept["pictures"], PICTURES)
        bad = dict(post, attachments=[{"kind": "picture", "path": "design/../a.png"}])
        self.assertIsNone(store.check_job_posts({"schema": 1, "posts": [bad]}), "the store refuses a path the writer never makes")
        self.assertEqual(optionsets.pictures(["design/../a.png", "/design/a.png", "design/a b.png", "design/brief.md", 7]), [])


class JobPost(unittest.TestCase):
    def test_a_design_picks_post_carries_its_sets_pictures(self):
        asked = []
        (post,) = jobposts.posts_of("example-co", [event("design-pick", "filed")], set(), {7: DIGEST}.get, NOW,
                                    read_pictures=lambda job, chosen: asked.append((job, chosen)) or optionsets.set_pictures(TREE, "design/options", chosen))
        self.assertEqual(asked, [("design-pick", SET)])
        self.assertEqual(post["attachments"], PICTURES)
        self.assertEqual(post["text"], "Design pick: Option B reads best on the phone.")

    def test_any_other_post_carries_none(self):
        def never(*_a):
            raise AssertionError("no set named, nothing read")
        plain = "**TL;DR:** Nothing moved.\n"
        quiet, failed = jobposts.posts_of("example-co", [event("site-keeper", "filed"), event("design-pick", "failed", words="timed out")], set(),
                                          {7: plain}.get, NOW, read_pictures=never)
        self.assertNotIn("attachments", quiet)
        self.assertNotIn("attachments", failed)
        (empty,) = jobposts.posts_of("example-co", [event("design-pick", "filed")], set(), {7: DIGEST}.get, NOW, read_pictures=lambda *_a: [])
        self.assertNotIn("attachments", empty, "a set whose pictures are gone")


class TheTick(unittest.TestCase):
    # A job of these tests' own: no business's schedules/ is read.
    JOB = ("---\nname: Design pick\npurpose: Picks one option of each set\ncategory: keeper\nwhen: daily 08:30\ntools: [github-read]\n"
           "model: gateway\ncitations: true\nmay_file: 0\nrepos: [app]\noption_sets: design/options\n---\nPick one option of this set, with the reasons for it.\n")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with open(os.path.join(folder.name, "design-pick.md"), "w", encoding="utf-8") as handle:
            handle.write(self.JOB)
        seam = patch.object(session_tick, "schedules_dir", return_value=folder.name)
        seam.start()
        self.addCleanup(seam.stop)

    def reader(self, body):
        """A real Reader over the repository's fake GitHub: the digest #7 and the control repository's tree."""
        gh = fake_github.FakeGitHub()
        gh.repos.append(fake_github.repo(fake_github.CONTROL))
        gh.items[fake_github.CONTROL] = [{"number": 7, "title": "Design pick digest", "body": body, "state": "open", "labels": []}]
        gh.trees = {fake_github.CONTROL: list(TREE)}
        return session_tick.Reader(gh, fake_github.cfg(), NOW, False)

    def test_the_tick_reads_the_picked_sets_folder_from_the_repository(self):
        reader = self.reader(DIGEST)
        (post,) = session_tick.job_posts_of(reader, "example-co", [event("design-pick", "filed")])
        self.assertEqual(post["attachments"], PICTURES)
        self.assertFalse([w for w in reader.warnings if "option sets" in w], reader.warnings)

    def test_a_job_without_option_sets_reads_no_tree(self):
        reader = self.reader(DIGEST)
        with patch.object(reader.gh, "tree_paths", side_effect=AssertionError("not read")):
            (post,) = session_tick.job_posts_of(reader, "example-co", [event("site-keeper", "filed")])
        self.assertNotIn("attachments", post)

    def test_a_tree_that_cannot_be_read_is_a_warning_and_no_pictures(self):
        reader = self.reader(DIGEST)
        with patch.object(reader.gh, "tree_paths", side_effect=GitHubError(502, "GET", "repos/example-org/control/git/trees/main", "Bad Gateway")):
            (post,) = session_tick.job_posts_of(reader, "example-co", [event("design-pick", "filed")])
        self.assertNotIn("attachments", post)
        self.assertEqual(post["text"], "Design pick: Option B reads best on the phone.", "posted as before")
        found = [w for w in reader.warnings if "option sets" in w]
        self.assertEqual(len(found), 1, reader.warnings)
        self.assertIn("502", found[0])


class AnOlderStore(unittest.TestCase):
    """The tick runs from this repository's newest code, the store from its last pin: a store from before control#6185
    refuses the whole batch (400) for one post's `attachments`. The posts go without them; nothing else is lost."""
    POSTS = [{"key": "design-pick-1", "schedule": "design-pick", "text": "Design pick: B.", "attachments": PICTURES},
             {"key": "site-keeper-1", "schedule": "site-keeper", "text": "Site keeper: nothing new."}]

    def send(self, posts, answers):
        sent, warnings = [], []

        def answer(request, **_k):
            sent.append(json.loads(request.data)["posts"])
            return answers[len(sent) - 1]
        with patch.object(session_tick, "fresh_identity", lambda broker: "identity"), patch.object(session_tick.brokerclient, "answer", answer):
            counts = session_tick.send_job_posts("http://broker.invalid", posts, warnings)
        return sent, counts, warnings

    def test_a_refused_batch_goes_again_without_its_pictures(self):
        taken = (200, {"results": [{"key": "design-pick-1", "result": "posted"}, {"key": "site-keeper-1", "result": "posted"}]})
        sent, counts, warnings = self.send(self.POSTS, [(400, {"error": "refused"}), taken])
        self.assertEqual(sent, [self.POSTS, [{k: v for k, v in post.items() if k != "attachments"} for post in self.POSTS]])
        self.assertEqual(counts, {"posted": 2})
        self.assertEqual(warnings, ["a design pick's pictures were left off its post: the session store does not take them yet"])

    def test_a_batch_without_pictures_is_sent_once(self):
        sent, counts, warnings = self.send(self.POSTS[1:], [(400, {"error": "refused"})])
        self.assertEqual((len(sent), counts), (1, {}))
        self.assertEqual(warnings, ["the jobs channel was not posted: the account broker answered 400"])

    def test_a_store_that_is_away_is_not_asked_twice(self):
        sent, _counts, warnings = self.send(self.POSTS, [(503, {"error": "unavailable"})])
        self.assertEqual((len(sent), len(warnings)), (1, 1))

    def test_a_store_that_takes_them_gets_them_once(self):
        sent, counts, warnings = self.send(self.POSTS, [(200, {"results": [{"key": "design-pick-1", "result": "posted"}]})])
        self.assertEqual((sent, counts, warnings), ([self.POSTS], {"posted": 1}, []))


class Media(unittest.TestCase):
    """A media writer's stored renders fill in the work post's `renders`."""

    def posts(self, events):
        context = W.ctx()
        modules, repo_line = W.workposts.lines_of(context, events)
        return W.workposts.posts_of(context, events, {}, W.Roster(), {"github:42#7": "fandroid"}, W.NOW, modules, repo_line)

    def test_stored_renders_fill_in_the_attachment_list(self):
        shots = [W.event("artifact.recorded", {"run_id": 5, "key": f"example-co/5-1/{n}.png", "name": f"{n}.png", "kind": "render",
                                               **({"state": s} if s else {})}, key=f"m{n}") for n, s in
                 (("x1", None), ("after", "after"), ("x2", None), ("before", "before"), ("x3", None))]
        notes = W.event("artifact.recorded", {"run_id": 5, "key": "example-co/5-1/log.txt", "name": "log.txt", "kind": "log"}, key="mlog")
        (post,) = self.posts(shots + [notes])
        self.assertEqual([r["key"].rsplit("/", 1)[-1] for r in post["renders"]], ["before.png", "after.png", "x1.png", "x2.png"],
                         "before and after first, at most 4, no file that is not a picture")
        self.assertEqual([r.get("state") for r in post["renders"]], ["before", "after", None, None])


if __name__ == "__main__":
    unittest.main()
